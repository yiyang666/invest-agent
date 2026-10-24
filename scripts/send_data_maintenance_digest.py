"""Send one evidence-bound nightly maintenance and portfolio card to the authorized group."""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta
from decimal import Decimal
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from zoneinfo import ZoneInfo

from build_notification_card import build_card, build_portfolio_card

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / "data/private/automation/data-maintenance-state.json"
DATABASE = ROOT / "data/private/invest_agent.sqlite3"
LEDGER_DIR = ROOT / "data/private/automation"
CHAT_ID = "oc_e997b73af8a921f1a4a7f38986dcd745"


def _read_snapshot(day: str) -> dict | None:
    if not DATABASE.is_file():
        return None
    with sqlite3.connect(DATABASE.as_uri() + "?mode=ro", uri=True) as con:
        row = con.execute("SELECT payload_json FROM portfolio_snapshots ORDER BY captured_at DESC LIMIT 1").fetchone()
    if row is None:
        return None
    snapshot = json.loads(row[0])
    if not isinstance(snapshot, dict) or str(snapshot.get("as_of", ""))[:10] != day:
        return None
    if snapshot.get("quality_status") not in ("pass", "partial"):
        return None
    positions = snapshot.get("positions")
    if not isinstance(positions, list):
        return None
    fund_total = sum((Decimal(str(p["market_value"])) for p in positions), Decimal(0))
    if abs(fund_total - Decimal(str(snapshot["total_fund_value"]))) > Decimal("0.01"):
        return None
    if abs(fund_total + Decimal(str(snapshot["cash"])) - Decimal(str(snapshot["total_assets"]))) > Decimal("0.01"):
        return None
    return snapshot


def build_digest(report: dict, state: dict, snapshot: dict | None) -> dict:
    run_at = datetime.fromisoformat(report["run_at"])
    day = run_at.date().isoformat()
    jobs = report.get("jobs", [])
    names = {
        "portfolio_daily": "持仓快照", "fund_data_daily": "基金净值",
        "market_daily_series": "每日市场", "market_weekly_context": "每周市场",
        "market_monthly_context": "每月市场", "market_quarterly_context": "每季市场",
    }
    lines = []
    for job in jobs:
        failed = job.get("failures", 0)
        line = (("✅ " if job.get("status") == "complete" else "⚠️ ")
                + names.get(job.get("job_id"), str(job.get("job_id")))
                + f"：{job.get('commands', 0) - failed}/{job.get('commands', 0)} 项成功"
                + (f"，{failed} 项失败" if failed else ""))
        if job.get("job_id") == "fund_data_daily":
            results = job.get("results", [])
            result = results[0].get("result", {}) if results else {}
            summary = result.get("summary", {}) if isinstance(result, dict) else {}
            if isinstance(summary, dict):
                quality = [("陈旧", summary.get("stale", 0)),
                           ("拒绝", summary.get("rejected", 0)),
                           ("错误", summary.get("errors", 0))]
                line += "；" + "、".join(f"{label}{count}" for label, count in quality)
        lines.append(line)
    if not lines:
        lines.append("本轮无到期作业；请核对调度状态")
    state_job = state.get("jobs", {}).get("portfolio_daily", {})
    portfolio_ok = state_job.get("last_success_period") == day
    if not portfolio_ok:
        snapshot = None
    complete = report.get("status") == "complete" and snapshot is not None
    summary = f"到期 {len(jobs)} 项，成功 {report.get('completed_job_count', 0)} 项，失败 {report.get('failed_job_count', 0)} 项"
    detail = "\n".join(lines)
    if snapshot is None:
        detail += "\n⚠️ 今日持仓快照未通过本轮成功、日期与资产核对；不展示旧持仓。"
        return build_card("数据维护与持仓日报", day, summary, detail, "error")
    card = build_portfolio_card(snapshot, subtitle=day + " · 数据维护与持仓日报")
    card["header"]["title"]["content"] = "数据维护与持仓日报"
    card["header"]["template"] = "blue" if complete else "red"
    card["config"]["summary"]["content"] = "数据维护与持仓日报 · " + summary
    card["body"]["elements"].insert(1, {"tag": "markdown", "content": "**" + summary + "**\n" + detail})
    if snapshot.get("quality_status") == "partial":
        card["body"]["elements"].insert(2, {"tag": "markdown", "content": "⚠️ 持仓快照质量为 partial，请核对缺失项。"})
    return card


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    report = json.loads(args.report.read_text(encoding="utf-8"))
    run_at = datetime.fromisoformat(report["run_at"])
    day = run_at.date().isoformat()
    state = json.loads(STATE.read_text(encoding="utf-8"))
    snapshot = _read_snapshot(day)
    card = build_digest(report, state, snapshot)
    if args.dry_run:
        print(json.dumps(card, ensure_ascii=False))
        return 0
    age = datetime.now(ZoneInfo("Asia/Shanghai")) - run_at
    if age < timedelta(minutes=-5) or age > timedelta(hours=6):
        print("Refusing to send a historical maintenance report", file=sys.stderr)
        return 2
    LEDGER_DIR.mkdir(parents=True, exist_ok=True)
    ledger = LEDGER_DIR / f"data-maintenance-notification-{day}.json"
    if ledger.exists():
        print("Notification already attempted; inspect ledger before any resend", file=sys.stderr)
        return 2
    ledger.write_text(json.dumps({"status": "attempting", "date": day}, ensure_ascii=False), encoding="utf-8")
    ledger.chmod(0o600)
    try:
        result = subprocess.run(
            ["lark-cli", "im", "+messages-send", "--as", "bot", "--chat-id", CHAT_ID,
             "--msg-type", "interactive", "--content", json.dumps(card, ensure_ascii=False),
             "--idempotency-key", "invest-data-maintenance-" + day],
            capture_output=True, text=True, timeout=90, check=False,
        )
        try:
            response = json.loads(result.stdout)
        except ValueError:
            response = {}
        success = result.returncode == 0 and response.get("ok") is True
        status = "sent" if success else "unknown_or_failed"
        ledger.write_text(json.dumps({"status": status, "date": day,
                                      "message_id": response.get("data", {}).get("message_id")},
                                     ensure_ascii=False), encoding="utf-8")
        print("FEISHU_STATUS=" + status)
        return 0 if success else 1
    except subprocess.TimeoutExpired:
        ledger.write_text(json.dumps({"status": "unknown_or_failed", "date": day},
                                     ensure_ascii=False), encoding="utf-8")
        print("FEISHU_STATUS=unknown_or_failed", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
