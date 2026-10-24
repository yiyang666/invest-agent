"""CLI entry point for the 6211 v2.1 daily operational kernel.

Designed to be called every morning (or after nightly data sync) by Codex /
automation to generate structured account-aware operational instructions and
Feishu Card 2.0 payloads.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from invest_agent.decision.kernel_6211 import evaluate_daily_kernel_6211
from scripts.build_notification_card import build_card


def build_kernel_feishu_card(summary: dict) -> dict:
    insts = summary["instructions"]
    warns = summary["warnings"]
    acct = summary["account"]
    kind = "action" if insts else ("error" if warns else "normal")
    title = (
        f"🚨 6211 早盘人工复核（{len(insts)} 项建议）"
        if insts
        else ("⚠️ 6211 早盘巡检提醒（定投/水位需留意）" if warns else "✅ 6211 早盘巡检（今日无主动申赎建议）")
    )
    subtitle = f"{summary['date']} · {summary['kernel_version']} · {summary['window_phase']}"
    headline = (
        f"总资产 ¥{acct['total_assets_cny']:,.2f} ｜ 活期宝有效余额 ¥{acct['effective_wallet_cash_cny']:,.2f} "
        f"｜ 本月定投预留 ¥{acct['reserved_for_remaining_dca_cny']:,.2f} ｜ 机动可用 ¥{acct['discretionary_wallet_cny']:,.2f}"
    )
    return build_card(title, subtitle, headline, summary["markdown_brief"], kind=kind)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the 6211 v2.1 stateful daily operational kernel")
    parser.add_argument("--json", action="store_true", help="Print structured JSON summary")
    parser.add_argument("--card", action="store_true", help="Print Feishu Card 2.0 JSON payload")
    parser.add_argument("--pending-topup", type=float, default=None, help="Record/override uncaptured wallet recharge (CNY)")
    parser.add_argument("--target-buffer", type=float, default=None, help="Record/override target wallet buffer in CNY (default: 1200.0)")
    parser.add_argument("--output", type=Path, default=None, help="Optional path to write JSON report")
    args = parser.parse_args()

    summary = evaluate_daily_kernel_6211(
        ROOT,
        pending_topup_override_cny=args.pending_topup,
        wallet_buffer_override_cny=args.target_buffer,
        persist=True,
    )

    out_path = args.output or (ROOT / "data/private/automation" / f"kernel-6211-{summary['date']}.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    try:
        from invest_agent.web.checklist_6211_service import Kernel6211Journal
        Kernel6211Journal(ROOT).ingest(summary)
    except Exception:
        pass

    if args.card:
        print(json.dumps(build_kernel_feishu_card(summary), ensure_ascii=False, indent=2))
    elif args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print(summary["markdown_brief"])


if __name__ == "__main__":
    main()
