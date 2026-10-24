"""Read-only 6211 review reminders for the existing nightly notification job."""

from __future__ import annotations

import argparse
from datetime import date, datetime
import json
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from invest_agent.web.read_model import Dashboard


def check_daily_signals(root: Path = ROOT) -> dict:
    dashboard = Dashboard(root)
    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    trial = dashboard.trial_6211()
    satellite = dashboard.satellite_industries()
    routes = satellite.get("candidate_routes", [])
    events = []
    stage1_count = 0
    for route in routes:
        signal = route.get("signal") or {}
        if signal.get("status") != "ready":
            continue
        try:
            nav_date = date.fromisoformat(str(signal.get("nav_date")))
        except ValueError:
            continue
        if not 0 <= (now.date() - nav_date).days <= 7:
            continue
        stage = signal.get("stage")
        if stage == "stage1_trough_watch":
            stage1_count += 1
        if stage not in {"stage2_entry_confirmed", "overbought_alert"}:
            continue
        events.append({
            "kind": "low_rebound_observation" if stage == "stage2_entry_confirmed" else "high_volatility_observation",
            "fund_code": route.get("fund_code"),
            "fund_name": route.get("fund_name"),
            "nav_date": signal.get("nav_date"),
            "research_score": signal.get("odds_score"),
            "rsi_13": signal.get("rsi_13"),
        })
    events.sort(key=lambda item: (item["kind"], -(item["research_score"] or 0), item["fund_code"] or ""))
    stage2_count = sum(event["kind"] == "low_rebound_observation" for event in events)
    overbought_count = sum(event["kind"] == "high_volatility_observation" for event in events)
    month_end_review = 25 <= now.day <= 28
    review_required = bool(events) or month_end_review
    alerts = [
        {
            "category": "卫星入场观察" if event["kind"] == "low_rebound_observation" else "高位观察（先核对持仓）",
            "fund_code": event["fund_code"],
            "fund_name": event["fund_name"],
            "reason": "低位回升观察" if event["kind"] == "low_rebound_observation" else "短期偏热观察",
            "nav_date": event["nav_date"],
        }
        for event in events
    ]
    if month_end_review:
        alerts.append({"category": "月末资金复核", "reason": "核对渠道定投实扣、在途与可用余额，再研究防御仓缺口。"})

    lines = [
        f"{'🚨' if review_required else '✅'} 【6211 人工复核观察】{now.date().isoformat()}",
        f"研究规格 {trial.get('strategy_id', 'cashflow_6211')}@{trial.get('version', '未知')}；注册状态：{'研究候选' if trial.get('registered') else '未登记'}。",
        "此为申赎人工复核提醒；回测中的固定金额和赎回比例不是当前账户的订单建议。",
    ]
    if events:
        for event in events:
            label = "低位回升" if event["kind"] == "low_rebound_observation" else "短期偏热"
            lines.append(
                f"- {label}：{event['fund_code']} {event['fund_name']}；"
                f"净值日 {event['nav_date']}；研究评分 {event['research_score']}；RSI13 {event['rsi_13']}。"
            )
        lines.append("请核对真实持仓、持有批次、在途、可用预算、当前费率与风险后，再决定是否手动申赎。")
    else:
        lines.append("当前无需额外复核的卫星净值观察事件。")
    if month_end_review:
        lines.append("- 月末资金复核：核对渠道实际扣款及钱包可用余额，再研究债券和黄金缺口；本脚本不推断剩余可用金额。")
    lines.append("v2.1 规格含防僵尸、同赛道去重、单只7.5%上限、二档止盈与三合一清仓；本巡检未逐项执行这些账户级规则，不能以“无观察事件”判断“无申赎信号”。")
    lines.append("当前仅是候选净值观察与月末提醒；未核对实际持仓、持有批次、历史止盈、可用预算、实时渠道费用或防御仓调整，不计算订单金额或份额。")
    return {
        "as_of": now.isoformat(),
        "date": now.date().isoformat(),
        "strategy_id": trial.get("strategy_id"),
        "strategy_version": trial.get("version"),
        "registration_mode": trial.get("mode"),
        "signal_scope": "observation_only_not_complete_v2_1_execution",
        "review_required": review_required,
        "action_required": review_required,
        "action_type": "manual_review" if review_required else "none",
        "alerts": alerts,
        "stage2_count": stage2_count,
        "stage1_count": stage1_count,
        "overbought_count": overbought_count,
        "events": events,
        "markdown_message": "\n".join(lines),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Check 6211 manual review reminders")
    parser.add_argument("--json", action="store_true", help="Print JSON output")
    parser.add_argument("--notify-only-on-review", action="store_true", help="Print only when observations need human review")
    parser.add_argument("--notify-only-on-action", action="store_true", help="Print only when review is required")
    args = parser.parse_args()
    result = check_daily_signals()
    if (args.notify_only_on_action or args.notify_only_on_review) and not result["review_required"]:
        return
    print(json.dumps(result, ensure_ascii=False, indent=2) if args.json else result["markdown_message"])


if __name__ == "__main__":
    main()
