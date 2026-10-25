"""Export the reproducible 7-variant comparison report for cashflow_6211 v2.3.3 (Focused Satellite Cap-3, Twin-Group Deduplication & 1500/2000/2800 Tranches).

Reads the frozen 19-C-share pool research snapshot and runs:
1) global_expanded_lifecycle (v2.1.1 baseline, 1200 buffer)
2) v2_3_mod1_entry_only (Module 1: Right-Side Trend Protection)
3) v2_3_mod1_mod2_entry_exit (Module 1 + Module 2: MA20 Trailing Profit Lock & 30d Unharvested Breakdown Stop)
4) v2_3_dynamic_coupled (v2.3.0: Coupled gold with satellite)
5) v2_3_1_dynamic_coupled (v2.3.1: Decoupled gold from satellite, retained ERP coupling)
6) v2_3_2_dynamic_coupled (v2.3.2: Scheme 3 Solid 7.5% Gold Center + Closed-Loop Safeguards)
7) v2_3_3_focused_satellite (★ v2.3.3: Plan A Max-3 Concurrent Satellites & Twin-Group Deduplication + Plan B Focused 1500/2000/2800 Tranches)
"""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal as D
import hashlib
import json
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from invest_agent.backtest.cashflow_6211_research import Inputs, Ledger
OUTPUT = ROOT / "data/reports/cashflow_6211_converged_v2_3_3.json"
FROZEN_DIR = ROOT / "data/private/research/6211_buffer_v2_1_1/20261023T013139-852d6d7dc8"
FROZEN_DB = FROZEN_DIR / "input.sqlite3"
RESEARCH_SPEC_PATH = ROOT / "strategies/specs/cashflow_6211_v2_3_3.json"
FEES_PATH = FROZEN_DIR / "fees.json"

SCENARIOS_V233 = (
    ("v2_1_baseline_1200", "6211 v2.1.1 基准（15%卫星/7.5%单只/反弹>=18%止盈/无底线归集短债）", "global_expanded_lifecycle"),
    ("v2_3_mod1_entry_only", "模块1 · 客观右侧趋势保护（200d<0须上MA20＋持仓破MA20禁补＋反弹<=12%/RSI<=55）", "v2_3_mod1_entry_only"),
    ("v2_3_mod1_mod2_entry_exit", "模块1+2 · 右侧保护＋MA20跟踪止盈与满30天破位断腕（止盈上调至28%＋未止盈30d破MA20断腕）", "v2_3_mod1_mod2_entry_exit"),
    ("v2_3_coupled_gold", "v2.3.0 对照 · 黄金受卫星压制版（卫星>=12%时黄金强制压低至5%）", "v2_3_dynamic_coupled"),
    ("v2_3_1_decoupled_gold", "v2.3.1 对照 · 黄金卫星解耦但保留ERP跃升版", "v2_3_1_dynamic_coupled"),
    ("v2_3_2_dynamic_coupled", "v2.3.2 对照 · 黄金7.5%固态中枢＋非核心闭环防倒腾（未限并发持仓数）", "v2_3_2_dynamic_coupled"),
    ("v2_3_3_focused_satellite", "★ 6211 v2.3.3 卫星聚焦终极版（最多同时持仓3只＋高相关孪生组正交去重＋1500/2000/2800聚焦分档＋黄金7.5%固态中枢）", "v2_3_3_focused_satellite"),
)


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _sleeve_breakdown(ledger: Ledger, result: dict) -> dict:
    routes = set(ledger.inputs.routes)
    core_codes = ledger.core_codes
    last_row = result["daily"][-1]
    pos_vals = {k: D(v) for k, v in last_row["position_values"].items()}
    total_end = D(last_row["total_value_cny"])

    core_end = sum((v for k, v in pos_vals.items() if k in core_codes), D(0))
    bond_end = pos_vals.get("006932", D(0))
    gold_end = pos_vals.get("000216", D(0))
    sat_end = sum((v for k, v in pos_vals.items() if k in routes), D(0))
    cash_end = D(last_row["available_cash_cny"]) + D(last_row["distribution_receivable_cny"])

    sat_buy = sum((D(e["amount"]) for e in result["events"] if e["code"] in routes and e["side"] == "buy"), D(0))
    sat_sell = sum((D(e["amount"]) for e in result["events"] if e["code"] in routes and e["side"] == "sell"), D(0))
    sat_profit = sat_end + sat_sell - sat_buy
    sat_roi_pct = float(sat_profit / sat_buy * 100) if sat_buy > 0 else 0.0

    return {
        "satellite_buy_total_cny": float(sat_buy),
        "satellite_sell_total_cny": float(sat_sell),
        "satellite_ending_value_cny": float(sat_end),
        "satellite_net_profit_cny": round(float(sat_profit), 2),
        "satellite_simple_roi_pct": round(sat_roi_pct, 2),
        "ending_weights_pct": {
            "core": round(float(core_end / total_end * 100), 2),
            "bond": round(float(bond_end / total_end * 100), 2),
            "gold": round(float(gold_end / total_end * 100), 2),
            "satellite": round(float(sat_end / total_end * 100), 2),
            "cash": round(float(cash_end / total_end * 100), 2),
        },
    }


def build_v233_report() -> dict:
    db_path = FROZEN_DB if FROZEN_DB.is_file() else (ROOT / "data/private/invest_agent.sqlite3")
    spec = json.loads((FROZEN_DIR / "spec.json").read_text(encoding="utf-8"))
    raw_fees = json.loads(FEES_PATH.read_text(encoding="utf-8"))
    fees = {f["fund_code"]: f for f in raw_fees["funds"]} if "funds" in raw_fees else raw_fees
    inputs = Inputs(ROOT, db_path, spec, fees)
    start = date(2024, 1, 2)
    end = date(2026, 9, 30)

    variants = []
    for variant_id, label, runner_variant in SCENARIOS_V233:
        ledger = Ledger(inputs, start, end, initial_buffer_cny=1200, wallet_buffer_target_cny=1200)
        res = ledger.run(variant=runner_variant)
        m = res["metrics"]
        contrib = D(m["contributions_cny"])
        final_val = D(m["final_value_cny"])
        net_profit = final_val - contrib
        breakdown = _sleeve_breakdown(ledger, res)
        metrics_payload = {
            "xirr_pct": round(float(m["xirr_pct"]), 3) if m.get("xirr_pct") is not None else None,
            "time_weighted_return_pct": round(float(m["time_weighted_return_pct"]), 2),
            "annualized_volatility_pct": round(float(m["annualized_volatility_pct"]), 2) if m.get("annualized_volatility_pct") is not None else None,
            "maximum_drawdown_pct": round(float(m["maximum_drawdown_pct"]), 2),
            "total_contributions_cny": float(contrib),
            "final_value_cny": float(final_val),
            "net_profit_cny": round(float(net_profit), 2),
            "total_fees_cny": float(m["total_fees_cny"]),
            "redemption_fees_cny": float(m["redemption_fees_cny"]),
            "counts": m["counts"],
            "sleeve_attribution": breakdown,
            "result_sha256": res["result_sha256"],
        }
        variants.append({
            "variant_id": variant_id,
            "label": label,
            "runner_variant": runner_variant,
            "wallet_buffer_cny": 1200.0,
            "metrics": metrics_payload,
        })

    selected_metrics = next(v["metrics"] for v in variants if v["variant_id"] == "v2_3_3_focused_satellite")
    return {
        "report_type": "cashflow_6211_converged_trial",
        "strategy_id": "cashflow_6211",
        "strategy_version": "2.3.3",
        "generated_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
        "mode": "research_only",
        "classification": "converged_v2_3_3_focused_satellite_backtest",
        "selected_variant_id": "v2_3_3_focused_satellite",
        "period": {"start_date": str(start), "end_date": str(end)},
        "monthly_cashflow_cny": 5000,
        "wallet_buffer_cny": 1200,
        "total_contributions_cny": selected_metrics["total_contributions_cny"],
        "method_limits": [
            "核心仓 60% 严格按已锁定的 11 只基金日/周四/月首日定投计划执行，遵守 QDII 渠道单日 10 元限额，绝不移入高波动行业/科创100基金。",
            "卫星仓基于 19 只已核验 C 类候选池净值与真实渠道日限额回放，在模块1（客观右侧趋势保护）与模块2（MA20跟踪止盈/满30天破位断腕）之上，新增方案A（最多同时持有3只活跃卫星＋日收益相关度>0.92的4对孪生指数跨持仓正交去重）与方案B（聚焦三档分笔 ¥1,500 / ¥2,000 / ¥2,800），彻底终结卫星仓开超市。",
            "40% 非核心仓保持方案3黄金 7.5% 固态战略中枢（破位/过热回归 5.0% 防守底仓）与月末第一顺位现金流补金；短债动态呼吸（10%～35%）；Stage-1 预装弹药上限升至 ¥2,800，并在满 3 只并发槽位或月末归集窗口（25日后）自动静默。",
        ],
        "gate": {
            "status": "blocked",
            "reason": "v2.3.3 试运行规格已冻结；默认处于 advisory_only 模式，所有申赎须经用户根据当日渠道记录人工确认执行。",
        },
        "provenance": {
            "script_path": "scripts/export_v2_3_3_dynamic_6211.py",
            "script_sha256": file_sha256(Path(__file__).resolve()),
            "database_snapshot_sha256": file_sha256(db_path),
            "research_spec_sha256": file_sha256(RESEARCH_SPEC_PATH),
        },
        "variants": variants,
    }


def main() -> None:
    report = build_v233_report()
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    selected = next(item for item in report["variants"] if item["variant_id"] == report["selected_variant_id"])
    print(OUTPUT)
    print(json.dumps(selected["metrics"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
