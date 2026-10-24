"""Raw-first supplemental cash distributions from AKShare's reviewed FHSP page.

Only public HTML is fetched; no JavaScript evaluation, no automatic retries.
The existing distribution store evaluates the complete batch before publishing.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime
from decimal import Decimal
from io import StringIO
import json
from pathlib import Path
import re
import sqlite3
import sys
from uuid import uuid4
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from invest_agent.data.archive import archive_raw_payload, load_raw_payload
from invest_agent.data.contracts import FundDistributionBatch, FundDistributionRecord, VisibilityStatus
from invest_agent.data.store import FundDataStore
from invest_agent.domain.portfolio import QualityIssue, QualitySeverity


def parse_html(html, code, now):
    import pandas as pd
    tables = pd.read_html(StringIO(html))
    table = next((t for t in tables if any(("每份" in str(c) or "每10份" in str(c)) and "分红" in str(c) for c in t.columns)), None)
    if table is None:
        raise ValueError("cash distribution table with explicit per-share amount missing")
    columns = {str(c): c for c in table.columns}
    ex = next(c for s, c in columns.items() if "除息日" in s)
    amt = next(c for s, c in columns.items() if ("每份" in s or "每10份" in s) and "分红" in s)
    records = []
    for _, row in table.iterrows():
        when = date.fromisoformat(str(row[ex]).strip())
        raw = str(row[amt]).strip()
        match = re.fullmatch(r"(?:每(?P<units>10|1)?份派现金)?(?P<value>[0-9]+(?:\.[0-9]+)?)元?", raw)
        if match is None:
            raise ValueError("invalid explicit per-share cash amount")
        denominator = Decimal(match.group("units") or ("10" if "每10份" in str(amt) else "1"))
        value = Decimal(match.group("value")) / denominator
        if value <= 0:
            raise ValueError("nonpositive dividend")
        records.append(FundDistributionRecord(
            fund_code=code, ex_date=when, cash_per_share=value,
            source_text=f"FHSP explicit cash_per_share={value}; ex_date={when}",
            announcement_at=None, source_observed_at=now, first_seen_at=now,
            visibility_status=VisibilityStatus.HISTORICAL_VISIBILITY_ASSUMED))
    return tuple(records)


def main():
    import requests
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fund-code", required=True)
    parser.add_argument("--replay-raw-batch-id")
    args = parser.parse_args()
    if re.fullmatch(r"\d{6}", args.fund_code) is None:
        parser.error("six-digit code required")
    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    batch_id = "emfhsp-" + now.strftime("%Y%m%dT%H%M%S") + "-" + uuid4().hex[:12]
    url = f"https://fundf10.eastmoney.com/fhsp_{args.fund_code}.html"
    if args.replay_raw_batch_id:
        receipt = load_raw_payload(root=ROOT / "data/raw/fund_batches", provider_id="eastmoney_fhsp",
                                   batch_id=args.replay_raw_batch_id)
        if receipt.request_parameters.get("fund_code") != args.fund_code:
            raise ValueError("raw replay code mismatch")
        body = receipt.payload
    else:
        response = requests.get(url, timeout=(5, 20), headers={"User-Agent": "Invest-Agent/1.0 personal research"})
        receipt = archive_raw_payload(root=ROOT / "data/raw/fund_batches",
            provider_id="eastmoney_fhsp", batch_id=batch_id, payload=response.content,
            content_type=response.headers.get("Content-Type", "text/html"), observed_at=now,
            request_parameters={"fund_code": args.fund_code, "url": url})
        response.raise_for_status()
        body = response.content
    issues = []
    try:
        records = parse_html(body.decode("utf-8"), args.fund_code, now)
    except (ValueError, StopIteration) as exc:
        records = ()
        issues.append(QualityIssue("invalid_fhsp_table", str(exc), QualitySeverity.ERROR))
    with sqlite3.connect(ROOT / "data/private/invest_agent.sqlite3") as con:
        parent = con.execute("SELECT n.batch_id FROM fund_nav_observations n JOIN data_batches b USING(batch_id) "
            "WHERE n.fund_code=? AND b.quality_status IN ('pass','partial') ORDER BY n.nav_date DESC LIMIT 1",
            (args.fund_code,)).fetchone()
    if not parent:
        raise ValueError("no validated parent NAV batch")
    batch = FundDistributionBatch(provider_id="akshare_eastmoney_distribution", batch_id=batch_id,
        source_nav_batch_id=parent[0], fetched_at=now, as_of=now, records=records,
        provenance="akshare==1.18.91:fund_open_fund_info_em:FHSP-explicit-per-share-v1",
        source_domain="fundf10.eastmoney.com", request_parameters={"fund_code": args.fund_code, "url": url},
        quality_issues=tuple(issues), raw_content_sha256=receipt.content_sha256)
    result = FundDataStore(ROOT / "data/private/invest_agent.sqlite3").publish_distribution_batch(batch)
    print(json.dumps({"batch_id": result.batch_id, "sha256": result.content_sha256,
        "raw_sha256": receipt.content_sha256, "records": result.published_records,
        "status": result.quality_report.status.value,
        "issues": [i.to_dict() for i in result.quality_report.issues]}, ensure_ascii=False))
    return 2 if result.quality_report.status.value == "fail" else 0


if __name__ == "__main__":
    raise SystemExit(main())
