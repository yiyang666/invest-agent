"""Replay selected successful public responses as a new, traceable child batch.

The parent raw archive and its failed quality result are never changed. No network.
"""
from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import json
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from invest_agent.data.archive import archive_raw_payload, load_raw_payload
from invest_agent.data.contracts import FundMetadataRequest, RawFundMetadataPayload
from invest_agent.data.providers import AkshareThsFundMetadataProvider
from invest_agent.data.store import FundDataStore


def replay(root, parent_id, codes, as_of):
    raw_root = root / "data/raw/fund_batches"
    parent = load_raw_payload(root=raw_root, provider_id="akshare_ths_metadata", batch_id=parent_id)
    envelope = json.loads(parent.payload)
    selected = set(codes)
    responses = [r for r in envelope["responses"] if r.get("fund_code") in selected]
    if len(responses) != len(selected) or any(r.get("status_code") != 200 or r.get("error_message") for r in responses):
        raise ValueError("subset must contain exactly one successful parent response per code")
    child_envelope = {**envelope, "responses": responses, "normalization_as_of": as_of.isoformat(),
                      "derived_from": {"batch_id": parent_id, "sha256": parent.content_sha256,
                                       "operation": "explicit_successful_response_subset"}}
    payload = json.dumps(child_envelope, ensure_ascii=False, sort_keys=True).encode()
    batch_id = parent_id + "-subset-" + hashlib.sha256(payload).hexdigest()[:10]
    parameters = {**parent.request_parameters, "fund_codes": ",".join(sorted(selected)),
                  "parent_batch_id": parent_id, "parent_raw_sha256": parent.content_sha256}
    receipt = archive_raw_payload(root=raw_root, provider_id=parent.provider_id, batch_id=batch_id,
        payload=payload, content_type=parent.content_type, observed_at=parent.observed_at,
        request_parameters=parameters)
    raw = RawFundMetadataPayload(provider_id=parent.provider_id, batch_id=batch_id, payload=payload,
        fetched_at=parent.observed_at, content_type=parent.content_type,
        provenance=f"offline subset of {parent_id}; original responses unchanged; no network",
        source_domain="fund.10jqka.com.cn", request_parameters=parameters)
    provider = AkshareThsFundMetadataProvider(verify_akshare_install=False)
    batch = provider.normalize(raw, FundMetadataRequest(tuple(sorted(selected)), as_of),
                               raw_content_sha256=receipt.content_sha256)
    result = FundDataStore(root / "data/private/invest_agent.sqlite3").publish_fund_metadata_batch(batch)
    return {"parent_batch_id": parent_id, "child_batch_id": batch_id,
            "quality_status": result.quality_report.status.value,
            "published_records": result.published_records, "raw_sha256": receipt.content_sha256,
            "quality_issues": [i.to_dict() for i in result.quality_report.issues]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--parent-batch-id", required=True)
    parser.add_argument("--fund-code", action="append", required=True)
    args = parser.parse_args()
    print(json.dumps(replay(ROOT, args.parent_batch_id, args.fund_code,
                            datetime.now(ZoneInfo("Asia/Shanghai"))), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
