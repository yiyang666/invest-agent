"""Capture allowlisted channel facts through read-only aijijin CLI commands."""

from __future__ import annotations

import argparse
from datetime import datetime
from decimal import Decimal, InvalidOperation
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.sync_fund_fee_rules import fetch_fee_rule


def amount(value):
    try:
        result = Decimal(str(value))
        return str(result) if result.is_finite() and result >= 0 else None
    except InvalidOperation:
        return None


def normalize_init(code: str, outer: dict) -> dict:
    if not outer.get("ok"):
        return {"fund_code": code, "purchase_status": "unknown", "failure": "channel_query_failed"}
    data = outer.get("data") or {}
    if isinstance(data.get("data"), dict):
        data = data["data"]
    bean = data.get("paramOpenFundAccBean") or {}
    if bean.get("fundCode") != code or not bean.get("fundName"):
        return {"fund_code": code, "purchase_status": "unknown", "failure": "identity_response_mismatch"}
    minimum, maximum = amount(data.get("minBuy")), amount(data.get("maxBuy"))
    remaining = amount(data.get("remainderBuyAmountOfDay"))
    status = "unknown"
    if str(data.get("buyStatus")) == "1" and minimum is not None and maximum is not None:
        feasible = Decimal(maximum) >= Decimal(minimum) and Decimal(maximum) > 0
        feasible = feasible and (remaining is None or Decimal(remaining) >= Decimal(minimum))
        status = "open" if feasible else "unavailable"
        # Technical sentinel ceilings are not a proven product-level daily limit.
        if feasible and ((remaining is not None and Decimal(remaining) < Decimal("10000000000"))
                         or Decimal(maximum) < Decimal("10000000000")):
            status = "limited"
    elif str(data.get("buyStatus")) == "0":
        status = "unavailable"
    if str(bean.get("productType")) in {"0105", "0107"} or bean.get("buyUrl") == "ren":
        status = "unavailable"
    return {"fund_code": code, "fund_name": bean["fundName"], "purchase_status": status,
            "minimum_purchase_cny": minimum,
            "minimum_additional_purchase_cny": amount(bean.get("minAddBuy")),
            "maximum_single_purchase_cny": maximum,
            "observed_remaining_daily_capacity_cny": remaining,
            "product_daily_limit_cny": None,
            "limit_note": "渠道maxBuy及剩余额度为当轮观测；技术上限不等于已证明的基金日限额；A/C共享额度未知",
            "fund_risk_level": data.get("fundRiskLevel"),
            "next_subscription_application_date": bean.get("appkday"),
            "platform_displayed_confirmation_date": bean.get("confirmDay"),
            "init_response_sha256": hashlib.sha256(json.dumps(outer, sort_keys=True).encode()).hexdigest()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fund-code", action="append", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    output = args.output.resolve()
    if not output.is_relative_to(ROOT / "data/private") or output.exists():
        parser.error("output must be a new file under data/private")
    codes = list(dict.fromkeys(args.fund_code))
    if any(re.fullmatch(r"[0-9]{6}", c) is None for c in codes):
        parser.error("invalid fund code")
    cli = ROOT / ".conda-env/bin/aijijin"
    rows = []
    fee_queries_enabled = True
    for code in codes:
        try:
            response = subprocess.run([str(cli), "fund", "subscribe-init", "--fund-code", code],
                                      capture_output=True, text=True, timeout=45, check=False)
            row = normalize_init(code, json.loads(response.stdout))
            if row.get("fund_name") and fee_queries_enabled:
                try:
                    row["fee_rule"] = fetch_fee_rule(cli, code)
                except (RuntimeError, ValueError, subprocess.TimeoutExpired):
                    row["fee_rule_status"] = "unknown"
                    fee_queries_enabled = False
            elif row.get("fund_name"):
                row["fee_rule_status"] = "not_queried_after_endpoint_failure"
        except (ValueError, subprocess.TimeoutExpired):
            row = {"fund_code": code, "purchase_status": "unknown", "failure": "channel_query_failed"}
        row["observed_at"] = datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds")
        rows.append(row)
        print(json.dumps({k: row.get(k) for k in ("fund_code", "fund_name", "purchase_status", "minimum_purchase_cny")}, ensure_ascii=False), flush=True)
    payload = {"schema_version": 1, "channel": "aijijin_thsfund_current_channel",
               "observed_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds"),
               "mode": "sanitized_read_only_research_evidence",
               "source_commands": ["aijijin fund subscribe-init --fund-code <code>", "aijijin fund fee-rule --fund-code <code>"],
               "raw_protected_response_persisted": False, "real_order_submission_allowed": False,
               "a_c_shared_limit_assumed": False, "routes": rows}
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x", encoding="utf-8") as target:
        json.dump(payload, target, ensure_ascii=False, indent=2)
        target.write("\n")
    output.chmod(0o600)


if __name__ == "__main__":
    main()
