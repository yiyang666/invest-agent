"""CLI entry point for the 6211 daily operational kernel.

Designed to be called every morning (or after nightly data sync) by Codex /
automation to generate structured account-aware operational instructions and
record the daily checklist snapshot. Pure decision logic decoupled from presentation.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys
from datetime import datetime
from decimal import Decimal, InvalidOperation
from importlib.metadata import PackageNotFoundError, version
import os
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from invest_agent.decision.kernel_6211 import SAT_THEME_MAP, evaluate_daily_kernel_6211
from invest_agent.execution.aijijin import normalize_redeem_preview, validate_endpoint_overrides
from invest_agent.web.read_model import Dashboard


def refresh_morning_account(root: Path) -> str | None:
    """Use the shared capture/lock without consuming tonight's scheduled job."""
    try:
        result = subprocess.run(
            [sys.executable, "-m", "invest_agent.automation.maintenance_cli", "run-job",
             "--workspace-root", str(root), "--job-id", "portfolio_daily", "--preserve-schedule"],
            cwd=root, capture_output=True, text=True, timeout=240, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return "早盘账户刷新未完成；旧快照仅供参考，暂停生成操作建议，请核对渠道后重新运行。"
    if result.returncode != 0:
        return "早盘账户刷新失败；旧快照仅供参考，暂停生成操作建议，请核对渠道后重新运行。"
    return None



def load_redeem_previews(root: Path, now: datetime) -> tuple[str | None, dict]:
    """Collect only sanitized, same-run previews for held satellites."""
    dashboard = Dashboard(root)
    snapshots = dashboard.portfolios()
    snapshot = snapshots[0] if snapshots else {}
    if str(snapshot.get("as_of", ""))[:10] != now.date().isoformat():
        return None, {}
    classifications = {f["code"]: f.get("position_bucket") for f in dashboard.funds(now)}
    routes = dashboard.json("config/satellite_observation_pool_v2.json", {}).get("routes", [])
    satellite_codes = set(SAT_THEME_MAP) | {
        str(r[key]) for r in routes for key in ("fund_code", "fund_family_id") if r.get(key)
    }
    positions = {
        p["fund_code"]: p for p in snapshot.get("positions", []) if
        p["fund_code"] not in {"006932", "000216"}
        and classifications.get(p["fund_code"]) != "核心仓"
        and (p["fund_code"] in satellite_codes or classifications.get(p["fund_code"]) == "卫星仓")
        and Decimal(p["shares"]) > 0
    }
    if not positions:
        return snapshot.get("id"), {}
    cli = Path(sys.executable).parent / "aijijin"

    def read(*args, payload=None):
        result = subprocess.run([str(cli), *args], input=payload, capture_output=True,
                                text=True, check=False, timeout=8)
        if result.returncode:
            raise ValueError("channel preview unavailable")
        response = json.loads(result.stdout)
        if response.get("ok") is not True or not isinstance(response.get("data"), dict):
            raise ValueError("invalid channel response")
        return response

    def records(node):
        if isinstance(node, dict):
            if "fundCode" in node and "transAccIdList" in node:
                yield node
            for value in node.values():
                yield from records(value)
        elif isinstance(node, list):
            for item in node:
                yield from records(item)

    previews = {}
    failures = (OSError, ValueError, KeyError, TypeError, InvalidOperation, subprocess.TimeoutExpired)
    try:
        if version("aijijin-sdk") != "0.2.1":
            return None, {}
        validate_endpoint_overrides(os.environ, approved_hosts=("trade.5ifund.com", "fund.10jqka.com.cn"))
        remaining = set(positions)
        accounts = {}
        for category in range(1, 8):
            envelope = read("holding", "list", "--share-category", f"{category:02d}")
            for item in records(envelope["data"]):
                code = str(item["fundCode"])
                if code in positions:
                    accounts.setdefault(code, []).append(item)
                    remaining.discard(code)
            if not remaining:
                break
    except failures + (PackageNotFoundError,):
        return None, {}

    for code, rows in accounts.items():
        try:
            if len(rows) != 1 or str(rows[0].get("combineFlag")) != "0":
                continue
            item = rows[0]
            raw_ids = item["transAccIdList"]
            raw_ids = raw_ids if isinstance(raw_ids, list) else [raw_ids]
            if len(raw_ids) != 1 or not isinstance(raw_ids[0], (int, str)) or not raw_ids[0]:
                continue
            account = str(raw_ids[0])
            matches = [row for row in item.get("fundPositonDetailList", [])
                       if str(row.get("transactionAccountId")) == account]
            available_raw = matches[0].get("availableVol") if len(matches) == 1 else item.get("availableVol")
            available = Decimal(str(available_raw))
            if not available.is_finite() or not 0 < available <= Decimal(positions[code]["shares"]):
                continue
            raw = read("fund", "redeem-render", "--stdin",
                       payload=json.dumps({"fundCode": code, "transactionAccountId": account}))
            preview = normalize_redeem_preview(raw, expected_fund_code=code)
            if Decimal(preview["available_units"]) != available:
                continue
            max_units = Decimal(str(raw["data"]["data"]["fundInfo"]["maxRedemptionVol"]))
            if not max_units.is_finite() or max_units <= 0:
                continue
            previews[code] = {**preview, "confirmed_available_units": str(available),
                              "maximum_redemption_units": str(max_units)}
        except failures:
            continue
    return snapshot.get("id"), previews


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the 6211 stateful daily operational kernel")
    parser.add_argument("--json", action="store_true", help="Print structured JSON summary")
    parser.add_argument("--pending-topup", type=float, default=None, help="Record/override uncaptured wallet recharge (CNY)")
    parser.add_argument("--target-buffer", type=float, default=None, help="Record/override target wallet buffer in CNY (default: 1200.0)")
    parser.add_argument("--output", type=Path, default=None, help="Optional path to write JSON report")
    parser.add_argument("--block-stale-data", action="store_true")
    args = parser.parse_args()

    refresh_error = refresh_morning_account(ROOT)
    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    snapshot_id, redemption_previews = load_redeem_previews(ROOT, now) if not refresh_error else (None, {})
    summary = evaluate_daily_kernel_6211(
        ROOT,
        now=now,
        redemption_snapshot_id=snapshot_id,
        redemption_previews=redemption_previews,
        pending_topup_override_cny=args.pending_topup,
        wallet_buffer_override_cny=args.target_buffer,
        persist=True,
        require_current_account_snapshot=True,
        account_refresh_error=refresh_error,
        maintenance_error="早盘数据未通过核验，详见网页维护记录" if args.block_stale_data else None,
    )

    out_path = args.output or (ROOT / "data/private/automation" / f"kernel-6211-{summary['date']}.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if out_path.is_file():
        history = out_path.parent / "kernel-history"
        history.mkdir(parents=True, exist_ok=True)
        history.chmod(0o700)
        previous = history / f"{out_path.stem}-{datetime.now(ZoneInfo('Asia/Shanghai')):%Y%m%dT%H%M%S%f}.json"
        previous.write_bytes(out_path.read_bytes())
        previous.chmod(0o600)
    out_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    out_path.chmod(0o600)

    try:
        from invest_agent.web.checklist_6211_service import Kernel6211Journal
        Kernel6211Journal(ROOT).ingest(summary)
    except Exception:
        pass

    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print(summary["markdown_brief"])


if __name__ == "__main__":
    main()
