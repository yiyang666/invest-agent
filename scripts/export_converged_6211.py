"""Archive the five 6211 v2.1 comparison runs for the local Web.

This reads the validated local fund store through the authoritative 11-fund Core DCA
and 20-fund multi-industry Satellite comparison script.
It never calls account or trading APIs.
"""

from __future__ import annotations

from datetime import datetime
import hashlib
import json
from pathlib import Path
from zoneinfo import ZoneInfo

from compare_buffer_and_core_boost_6211 import ROOT, run_ablation


OUTPUT = ROOT / "data/reports/cashflow_6211_converged_v2_1.json"
OUTPUT_V22 = ROOT / "data/reports/cashflow_6211_converged_v2_2.json"
SCENARIOS = (
    ("raw_20_no_buffer", "11基核心定投 + 20基全池无过滤 · 无钱包缓冲", 0.0, "managed_deep_value_boost", False, False, 0.05, False, False),
    ("raw_20_with_buffer", "11基核心定投 + 20基全池无过滤 · 缓冲 1200 元", 1200.0, "managed_deep_value_boost", False, False, 0.05, False, False),
    ("anti_zombie_allow_same_theme", "11基核心定投 + 20基防僵尸门禁（允许同赛道双买）", 1200.0, "managed_deep_value_boost", True, False, 0.05, False, False),
    ("converged_v2_0", "6211 v2.0 基准（防僵尸＋同赛道去重＋单只上限 5%＋无三合一清仓）", 1200.0, "managed_deep_value_boost", True, True, 0.05, False, False),
    ("converged_v2_1", "6211 v2.1 终极收敛（单只上限 7.5%＋二档止盈＋三合一清仓＋黄金过热回流短债）", 1200.0, "managed_deep_value_boost", True, True, 0.075, True, True),
)
SCENARIOS_V22 = (
    ("v2_1_fixed_1000_50k_init", "期初5万储备 · 固定 1000 元/笔基准（v2.1 固定规则在存量资产下的规模钝化对照）", 1200.0, 48800.0, "fixed_1000", 0.015),
    ("prop_15_50k_init", "期初5万储备 · 盲目按总资产 1.5% 线性放大（无视估值与信号分数）", 1200.0, 48800.0, "proportional", 0.015),
    ("prop_20_50k_init", "期初5万储备 · 盲目按总资产 2.0% 线性放大（无视估值与信号分数）", 1200.0, 48800.0, "proportional", 0.020),
    ("prop_25_50k_init", "期初5万储备 · 盲目按总资产 2.5% 线性放大（高位震荡放大回撤对照）", 1200.0, 48800.0, "proportional", 0.025),
    ("converged_v2_2_regime_gated", "6211 v2.2 进阶版 · 赔率与高分门控 1.75% 动态缩放＋1% 动态缓冲（适用10w+大资产）", 1200.0, 48800.0, "regime_gated_50k", 0.0175),
)


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def build_report() -> dict:
    variants = []
    for variant_id, label, wallet_buffer_cny, core_mode, anti_zombie, dedup_theme, single_sat_cap_pct, enable_three_in_one_exit, enable_gold_harvest in SCENARIOS:
        metrics = run_ablation(
            label=label,
            wallet_buffer_cny=wallet_buffer_cny,
            core_mode=core_mode,
            anti_zombie=anti_zombie,
            dedup_theme=dedup_theme,
            single_sat_cap_pct=single_sat_cap_pct,
            enable_three_in_one_exit=enable_three_in_one_exit,
            enable_gold_harvest=enable_gold_harvest,
        )
        variants.append({
            "variant_id": variant_id,
            "label": label,
            "wallet_buffer_cny": wallet_buffer_cny,
            "core_mode": core_mode,
            "anti_zombie": anti_zombie,
            "dedup_theme": dedup_theme,
            "single_sat_cap_pct": single_sat_cap_pct,
            "enable_three_in_one_exit": enable_three_in_one_exit,
            "enable_gold_harvest": enable_gold_harvest,
            "metrics": metrics,
        })
    selected_metrics = next(v["metrics"] for v in variants if v["variant_id"] == "converged_v2_1")
    return {
        "report_type": "cashflow_6211_converged_trial",
        "strategy_id": "cashflow_6211",
        "strategy_version": "2.1.0",
        "generated_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
        "mode": "research_only",
        "classification": "converged_manual_trial_backtest",
        "selected_variant_id": "converged_v2_1",
        "period": {"start_date": "2024-01-01", "end_date": "2026-09-30"},
        "monthly_cashflow_cny": 5000,
        "total_contributions_cny": selected_metrics["total_contributions_cny"],
        "method_limits": [
            "核心仓严格按已锁定的 11 只基金日/周四/月首日定投计划执行，并计入期初 1200 元活期宝缓冲垫。",
            "卫星仓基于 20 只多行业候选池点位净值回放，启用 200 日防僵尸门禁、同赛道去重、单只 7.5% 上限及三合一清仓闭环。",
            "黄金仓启用 >9% 且 RSI13>=75 过热回流短债机制；历史渠道费率与确认规则使用本地核验快照。",
        ],
        "gate": {"status": "blocked", "reason": "v2.1 试运行配置已收敛；本回测不解除账户级金额核对、产品规则和交易执行门禁。"},
        "provenance": {
            "script_path": "scripts/compare_buffer_and_core_boost_6211.py",
            "script_sha256": file_sha256(ROOT / "scripts/compare_buffer_and_core_boost_6211.py"),
            "database_snapshot_sha256": file_sha256(ROOT / "data/private/invest_agent.sqlite3"),
        },
        "variants": variants,
    }


def build_v22_report() -> dict:
    variants = []
    for variant_id, label, wallet_buffer_cny, init_bond_cny, sizing_mode, tranche_pct in SCENARIOS_V22:
        metrics = run_ablation(
            label=label,
            wallet_buffer_cny=wallet_buffer_cny,
            core_mode="managed_deep_value_boost",
            anti_zombie=True,
            dedup_theme=True,
            single_sat_cap_pct=0.075,
            enable_three_in_one_exit=True,
            enable_gold_harvest=True,
            initial_bond_capital_cny=init_bond_cny,
            sizing_mode=sizing_mode,
            proportional_tranche_pct=tranche_pct,
        )
        variants.append({
            "variant_id": variant_id,
            "label": label,
            "wallet_buffer_cny": wallet_buffer_cny,
            "initial_bond_capital_cny": init_bond_cny,
            "sizing_mode": sizing_mode,
            "proportional_tranche_pct": tranche_pct,
            "metrics": metrics,
        })
    selected_metrics = next(v["metrics"] for v in variants if v["variant_id"] == "converged_v2_2_regime_gated")
    return {
        "report_type": "cashflow_6211_converged_trial",
        "strategy_id": "cashflow_6211",
        "strategy_version": "2.2.0",
        "generated_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
        "mode": "research_only",
        "classification": "converged_scale_aware_reserve_backtest",
        "selected_variant_id": "converged_v2_2_regime_gated",
        "applicable_portfolio_scale_cny_min": 100000,
        "period": {"start_date": "2024-01-01", "end_date": "2026-09-30"},
        "monthly_cashflow_cny": 5000,
        "initial_capital_cny": 50000,
        "total_contributions_cny": selected_metrics["total_contributions_cny"],
        "method_limits": [
            "本回测针对已具备存量资产（模拟期初 5 万元启动金：1200 元活期缓冲 + 48800 元短债储备）或总资产跨越 10 万元后的中大资金场景。",
            "仅在全市场高赔率（沪深300 ERP>=5.65% 且狙击分>=55）或短债蓄水池超配（>25% 且狙击分>=60、ERP>=5.35%）时按总资产 1.75%（上限3000元）放大单笔出击；其余阶段保持 1000 元克制试探。",
            "当前低资产起步阶段仍以 v2.1.0（固定 1000 元/笔 + 1200 元缓冲垫）为默认试运行版本；v2.2.0 作为 10w+ 规模进阶储备版本独立注册。",
        ],
        "gate": {"status": "blocked", "reason": "v2.2.0 为 10w+ 资产规模进阶储备规格；当前实盘处于低资产起步期，默认采用 v2.1.0。"},
        "provenance": {
            "script_path": "scripts/compare_buffer_and_core_boost_6211.py",
            "script_sha256": file_sha256(ROOT / "scripts/compare_buffer_and_core_boost_6211.py"),
            "database_snapshot_sha256": file_sha256(ROOT / "data/private/invest_agent.sqlite3"),
        },
        "variants": variants,
    }


def main() -> None:
    report = build_report()
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    selected = next(item for item in report["variants"] if item["variant_id"] == report["selected_variant_id"])
    print(OUTPUT)
    print(json.dumps(selected["metrics"], ensure_ascii=False))

    report_v22 = build_v22_report()
    OUTPUT_V22.write_text(json.dumps(report_v22, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    selected_v22 = next(item for item in report_v22["variants"] if item["variant_id"] == report_v22["selected_variant_id"])
    print(OUTPUT_V22)
    print(json.dumps(selected_v22["metrics"], ensure_ascii=False))


if __name__ == "__main__":
    main()
