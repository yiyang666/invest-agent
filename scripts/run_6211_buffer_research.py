"""Two-buffer comparison on the already frozen global 19-route data bundle."""
from __future__ import annotations

import argparse
from datetime import date, datetime
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import sys
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from invest_agent.backtest.cashflow_6211_research import Inputs, Ledger, digest


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str) + "\n")
    path.chmod(0o600)


def run(root, spec_path):
    root = Path(root)
    spec = json.loads(Path(spec_path).read_text())
    protocol = spec["research_protocol"]
    if spec["status"] != "frozen" or spec["mode"] != "research_only":
        raise ValueError("frozen research specification required")
    if protocol["experiment"] != "wallet_buffer_comparison" or protocol["satellite_pool"] != "all_19_no_regional_comparisons":
        raise ValueError("use the global 19-route two-buffer protocol")
    if spec["execution_assumptions"].get("core_ac_shared_cap") is not False:
        raise ValueError("core A/C routes must remain independently purchasable")
    source = root / protocol["baseline_input_bundle"]
    source_manifest = json.loads((source / "data_manifest.json").read_text())
    source_db = source / "input.sqlite3"
    if hashlib.sha256(source_db.read_bytes()).hexdigest() != source_manifest["database_sha256"]:
        raise ValueError("source database hash mismatch")
    old_spec = json.loads((source / "spec.json").read_text())
    if spec["pool_snapshot"] != old_spec["pool_snapshot"]:
        raise ValueError("buffer experiment must not change the frozen fund pool")
    evidence_path = root / spec["core_ac_evidence"]["path"]
    evidence = json.loads(evidence_path.read_text())
    evidence_hash = hashlib.sha256(json.dumps(evidence, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    if evidence_hash != spec["core_ac_evidence"]["sha256"]:
        raise ValueError("core A/C evidence binding mismatch")
    run_id = datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y%m%dT%H%M%S") + "-" + digest(spec)[:10]
    out = root / spec["backtest_scenarios"]["output_root"] / run_id
    out.mkdir(parents=True, exist_ok=False)
    out.chmod(0o700)
    shutil.copyfile(source_db, out / "input.sqlite3")
    (out / "input.sqlite3").chmod(0o600)
    fees = json.loads((source / "fees.json").read_text())
    benchmark = json.loads((source / "benchmark_scenario.json").read_text())
    # The old benchmark configuration is preserved as provenance only. This
    # experiment does not run 631 or resurrect its shared-cap assumptions.
    inp = Inputs(root, out / "input.sqlite3", spec, fees, benchmark=benchmark)
    save(out / "spec.json", spec)
    save(out / "fees.json", fees)
    save(out / "core_ac_evidence.json", evidence)
    files = ("invest_agent/backtest/cashflow_6211_research.py", "scripts/run_6211_buffer_research.py",
             "scripts/sync_fund_fee_rules.py", "invest_agent/backtest/local_research.py",
             "invest_agent/metrics/rsi.py", "invest_agent/data/identity.py")
    save(out / "input_manifest.json", {
        "source_bundle": str(source.relative_to(root)), "source_manifest_sha256": digest(source_manifest),
        "database_sha256": source_manifest["database_sha256"], "spec_sha256": digest(spec),
        "fees_sha256": digest(fees), "source_data_manifest": source_manifest,
        "code_sha256": {f: hashlib.sha256((root / f).read_bytes()).hexdigest() for f in files},
        "remote_data_fetched": False, "core_ac_shared_cap": False,
        "satellite_route_count": len(inp.routes), "regional_backtests_run": False,
    })
    start, end = map(date.fromisoformat, protocol["primary_period"])
    results = {}
    for case in protocol["cases"]:
        result = Ledger(inp, start, end, monthly=protocol["monthly_contribution_cny"], strict_shared_caps=False,
                        initial_buffer_cny=case["initial_buffer_cny"],
                        wallet_buffer_target_cny=case["wallet_buffer_target_cny"]).run()
        metrics = result["metrics"]
        metrics["initial_buffer_cny"] = case["initial_buffer_cny"]
        metrics["wallet_buffer_target_cny"] = case["wallet_buffer_target_cny"]
        metrics["net_investment_profit_cny"] = str(Decimal(metrics["final_value_cny"]) - Decimal(metrics["contributions_cny"]))
        save(out / (case["case_id"] + ".json"), result)
        results[case["case_id"]] = result
        print(json.dumps({"case": case["case_id"], **{k: metrics[k] for k in (
            "xirr_pct", "maximum_drawdown_pct", "final_value_cny", "contributions_cny", "net_investment_profit_cny")}}, ensure_ascii=False), flush=True)
    baseline = results["buffer_1200"]
    previous = json.loads((source / "global_expanded_lifecycle.json").read_text())
    reproduces_previous = baseline["result_sha256"] == previous["result_sha256"]
    if protocol.get("historical_baseline_result_must_reproduce", True) and not reproduces_previous:
        raise AssertionError("1200 baseline did not reproduce prior frozen 19-route result")
    candidate = results["buffer_2000"]
    for case in protocol["cases"]:
        replay = Ledger(inp, start, end, monthly=protocol["monthly_contribution_cny"], strict_shared_caps=False,
                        initial_buffer_cny=case["initial_buffer_cny"],
                        wallet_buffer_target_cny=case["wallet_buffer_target_cny"]).run()
        if replay["result_sha256"] != results[case["case_id"]]["result_sha256"]:
            raise AssertionError("buffer case replay mismatch")
    repeat = Ledger(inp, start, end, monthly=protocol["monthly_contribution_cny"], strict_shared_caps=False,
                    initial_buffer_cny=2000, wallet_buffer_target_cny=2000).run()
    if repeat["result_sha256"] != candidate["result_sha256"]:
        raise AssertionError("2000 buffer replay mismatch")
    bm, cm = baseline["metrics"], candidate["metrics"]
    extra_capital = Decimal(cm["contributions_cny"]) - Decimal(bm["contributions_cny"])
    final_delta = Decimal(cm["final_value_cny"]) - Decimal(bm["final_value_cny"])
    comparison = {
        "initial_capital_difference_cny": str(extra_capital),
        "final_asset_difference_cny": str(final_delta),
        "difference_after_subtracting_extra_principal_cny": str(final_delta - extra_capital),
        "xirr_difference_pp": cm["xirr_pct"] - bm["xirr_pct"],
        "maximum_drawdown_signed_difference_pp": cm["maximum_drawdown_pct"] - bm["maximum_drawdown_pct"],
        "causal_claim": "matched_initial_capital_wallet_target_only" if extra_capital == 0 else "different_initial_capital_and_wallet_target",
    }
    summary = {"strategy_version": spec["strategy_version"], "run_id": run_id,
        "status": "completed_research_only", "source_data_reused": True,
        "baseline_reproduces_previous": reproduces_previous, "candidate_replay_matches": True,
        "all_cases_replay_match": True,
        "core_ac_shared_cap": False, "satellite_pool_size": len(inp.routes),
        "regional_backtests_run": False,
        "cases": {name: result["metrics"] for name, result in results.items()},
        "comparison": comparison, "automatic_strategy_switch": False}
    save(out / "summary.json", summary)
    report = ["# 6211 全球19条：1200/2000元资金垫对照", "",
        spec["purpose"], "",
        f"研究版本{spec['strategy_version']}，窗口{start}至{end}，每月{protocol['monthly_contribution_cny']}元。",
        f"两组初始资金分别为{baseline['metrics']['initial_buffer_cny']}、{candidate['metrics']['initial_buffer_cny']}元；常设预留目标分别1200、2000元。其余数据、费用和策略参数一致。", "",
        "|资金垫|总投入|期末资产|净投资利润|XIRR|最大回撤|平均现金及在途占比|",
        "|---|---:|---:|---:|---:|---:|---:|"]
    for name, result in results.items():
        m = result["metrics"]
        report.append(f"|{m['wallet_buffer_target_cny']}元|{m['contributions_cny']}|{m['final_value_cny']}|{m['net_investment_profit_cny']}|{m['xirr_pct']:.4f}%|{-m['maximum_drawdown_pct']:.4f}%|{m['average_cash_drag_pct']:.4f}%|")
    report += ["", f"期末资产差{final_delta}元，其中新增本金{extra_capital}元；扣除此本金后的净利润差{final_delta-extra_capital}元。",
        "初始资金差额为零时属于同资本对照。现金收益沿用原研究0%的假设。",
        "两组均通过确定性复跑。全部使用同一冻结本地数据。",
        "历史可见性、当前费用套用于历史、QDII时序等原研究限制继续有效。结果不自动更换当前策略。", "",
        "A/C证据：本地10月22日脱敏快照中，10月20日标普017641、019305、096001、008401均各10元已确认；纳指019441、019172同日也各10元已确认。用户2026-10-23确认A/C非共享额度。"]
    (out / "report.md").write_text("\n".join(report) + "\n")
    print("COMPLETE " + str(out), flush=True)
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spec", type=Path, default=ROOT / "strategies/specs/research/cashflow_6211_v2_1_1_buffer_research.json")
    args = parser.parse_args()
    run(ROOT, args.spec)


if __name__ == "__main__":
    main()
