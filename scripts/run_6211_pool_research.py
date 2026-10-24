"""Run a pre-frozen 6211 pool experiment from one immutable SQLite snapshot."""
from __future__ import annotations

import argparse
from copy import deepcopy
from datetime import date, datetime
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
from zoneinfo import ZoneInfo

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from invest_agent.backtest.cashflow_6211_research import Inputs, Ledger, digest, attribution_periods
from invest_agent.attribution import compare_cashflow_matched_paths, sequential_ablation_waterfall
from invest_agent.risk.stress import run_portfolio_stress


def save(path,value):
    path.write_text(json.dumps(value,ensure_ascii=False,indent=2,default=str)+"\n")
    path.chmod(0o600)


def stress(result,inputs):
    row=max(result["daily"],key=lambda r:sum(Decimal(v) for c,v in r["position_values"].items() if c in inputs.routes)/Decimal(r["total_value_cny"]))
    values={c:Decimal(v) for c,v in row["position_values"].items()}
    total=Decimal(row["total_value_cny"])
    values["cash_and_transit"]=total-sum(values.values(),Decimal(0))
    weights={c:v/total for c,v in values.items()}
    weights["cash_and_transit"]+=1-sum(weights.values(),Decimal(0))
    scenarios=[]
    for name in ("equity_correction","technology_crash","stocks_bonds_gold_selloff"):
        shocks={}
        for c in weights:
            tech=c in {"019441","019172","016452","000043","019861","160646"} or inputs.routes.get(c,{}).get("risk_cluster") in {"technology_hardware","technology_software"}
            if c=="cash_and_transit":shock=0
            elif c=="006932":shock=-.07 if name=="stocks_bonds_gold_selloff" else 0
            elif c=="000216":shock=-.15 if name=="stocks_bonds_gold_selloff" else 0
            elif name=="technology_crash":shock=-.50 if tech else -.15
            elif name=="equity_correction":shock=-.25 if tech else -.15
            else:shock=-.25
            shocks[c]=str(shock)
        scenarios.append({"scenario_id":name,"label":name,"steps":[{"step_id":"instant","sleeve_returns":shocks}]})
    spec={"schema_version":1,"stress_id":"6211_frozen_pool_nonprobabilistic_v1",
        "probability_model":"none_non_probabilistic_scenarios","target_drawdown_pct":"15",
        "stress_limit_drawdown_pct":"20","scenarios":scenarios}
    result=run_portfolio_stress(base_scenario={"allocation_profiles":[{"weights":{c:str(w) for c,w in weights.items()}}]},stress_spec=spec)
    result["tested_date"]=row["visible_date"]
    result["weight_selection"]="maximum_satellite_weight_day; outstanding cash is explicit"
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spec",type=Path,default=ROOT/"strategies/specs/research/cashflow_6211_v2_1_1_buffer_research.json")
    args=parser.parse_args()
    spec=json.loads(args.spec.read_text())
    if spec.get("research_protocol", {}).get("experiment") == "wallet_buffer_comparison":
        from scripts.run_6211_buffer_research import run
        run(ROOT, args.spec)
        return
    if spec["status"]!="frozen" or spec["mode"]!="research_only":raise ValueError("freeze research specification first")
    now=datetime.now(ZoneInfo("Asia/Shanghai"))
    run_id=now.strftime("%Y%m%dT%H%M%S")+"-"+digest(spec)[:10]
    out=ROOT/spec["backtest_scenarios"]["output_root"]/run_id
    out.mkdir(parents=True,exist_ok=False);out.chmod(0o700)
    db=out/"input.sqlite3"
    with sqlite3.connect(f"file:{ROOT/'data/private/invest_agent.sqlite3'}?mode=ro",uri=True) as source, sqlite3.connect(db) as dest:
        source.backup(dest)
    db.chmod(0o600)
    fees={r["fund_code"]:r for r in json.loads((ROOT/"config/fund_fee_rules_v1.json").read_text())["funds"]}
    extra=json.loads((ROOT/"data/private/6211-core-research-fees-2026-10-22.json").read_text())
    fees.update({r["fund_code"]:r["fee_rule"] for r in extra["routes"] if r.get("fee_rule")})
    benchmark=json.loads((ROOT/"config/backtest_research_scenario_v11.json").read_text())
    save(out/"spec.json",spec);save(out/"benchmark_scenario.json",benchmark)
    inp=Inputs(ROOT,db,spec,fees,benchmark=benchmark)
    save(out/"fees.json",fees)
    save(out/"data_manifest.json",{"nav":inp.provenance,"dividends":inp.distribution_manifest,
         "market":{s:[dict(r) for r in rows] for s,rows in inp.market.items()},
         "database_sha256":hashlib.sha256(db.read_bytes()).hexdigest(),
         "spec_sha256":digest(spec),"fees_sha256":digest(fees),
         "benchmark_sha256":digest(benchmark),
         "code_sha256":{p:hashlib.sha256((ROOT/p).read_bytes()).hexdigest() for p in (
            "invest_agent/backtest/cashflow_6211_research.py","scripts/run_6211_pool_research.py",
            "scripts/sync_fund_fee_rules.py","invest_agent/backtest/local_research.py",
            "invest_agent/metrics/rsi.py","invest_agent/attribution/engine.py","invest_agent/risk/stress.py")}})
    protocol=spec["research_protocol"]
    start,end=map(date.fromisoformat,protocol["primary_period"])
    results={}
    print("Frozen inputs and ledger validated: "+str(out),flush=True)
    for variant in protocol["main_variants"]:
        result=Ledger(inp,start,end).run(variant)
        results[variant]=result
        save(out/(variant+".json"),result)
        print(json.dumps({"variant":variant,**{k:result["metrics"][k] for k in ("xirr_pct","maximum_drawdown_pct","final_value_cny")}},ensure_ascii=False),flush=True)
    primary=results[protocol["primary_variant"]]
    repeat=Ledger(inp,start,end).run(protocol["primary_variant"])
    if repeat["result_sha256"]!=primary["result_sha256"]:raise AssertionError("deterministic replay mismatch")
    stages=[]
    for name,scope in zip(protocol["attribution_chain"],("baseline","combined_strategy_effect","total_policy_outcome")):
        stages.append({"stage_id":name,"claim_scope":scope,"metric_value":results[name]["metrics"]["final_value_cny"],
                       "evidence_sha256":results[name]["result_sha256"]})
    save(out/"attribution.json",{"waterfall":sequential_ablation_waterfall(stages),
        "matched_regional_vs_expanded":compare_cashflow_matched_paths(attribution_periods(primary),attribution_periods(results["regional_lifecycle"]))})
    sensitivities=[]
    cases=[("publication_plus1",{"publication_extra":1},{}),
           ("arrival_plus3",{"arrival_extra":3},{}),
           ("capacity_5000",{"satellite_cap":5000},{}),
           ("strict_core_shared_caps",{"strict_shared_caps":True},{}),
           ("volatility_floor24",{}, {"vol_floor":.24}),
           ("volatility_floor32",{}, {"vol_floor":.32})]
    for name,execution,parameters in cases:
        result=Ledger(inp,start,end,**execution).run(**parameters)
        save(out/(name+".json"),result)
        sensitivities.append({"case":name,**result["metrics"]})
        print("sensitivity "+name+" complete",flush=True)
    budget_runs=[]
    for monthly in protocol["monthly_contributions"]:
        candidate=primary if monthly==5000 else Ledger(inp,start,end,monthly=monthly).run()
        benchmark=Ledger(inp,start,end,monthly=monthly).run_benchmark()
        save(out/(f"benchmark_631_{monthly}.json"),benchmark)
        if monthly!=5000:save(out/(f"expanded_{monthly}.json"),candidate)
        budget_runs.append({"monthly_cny":monthly,"candidate":candidate["metrics"],"benchmark":benchmark["metrics"],
            "fair_comparison":compare_cashflow_matched_paths(attribution_periods(candidate),attribution_periods(benchmark))})
        print("631 matched budget "+str(monthly)+" complete",flush=True)
    rolling=[]
    for raw in protocol["rolling_starts"]:
        begin=date.fromisoformat(raw);stop=min(end,date(begin.year+1,begin.month,begin.day)-__import__('datetime').timedelta(days=1))
        candidate=Ledger(inp,begin,stop).run()
        regional=Ledger(inp,begin,stop).run("regional_lifecycle")
        rolling.append({"start":str(begin),"end":str(stop),"expanded":candidate["metrics"],"regional":regional["metrics"]})
    risk=stress(primary,inp)
    save(out/"stress.json",risk)
    # All windows and sensitivities were frozen before the first performance run.
    summary={"strategy_version":spec["strategy_version"],"run_id":run_id,"status":"completed_research_only",
        "spec_sha256":digest(spec),"deterministic_replay":True,
        "variants":[{"variant":k,**v["metrics"]} for k,v in results.items()],
        "sensitivity":sensitivities,"budgets":budget_runs,"rolling":rolling,
        "stress":risk["summary"],"limits":spec["known_blockers"],"no_automatic_promotion":True}
    save(out/"summary.json",summary)
    report=["# 6211 新池研究回测", "",f"版本：{spec['strategy_version']}；运行：{run_id}。仅历史探索，不解除旧证据隔离或实盘门禁。",
        "", "|方案|XIRR%|最大回撤%|期末资产|费用|", "|---|---:|---:|---:|---:|"]
    for name,result in results.items():
        m=result["metrics"];report.append(f"|{name}|{m['xirr_pct']:.3f}|{m['maximum_drawdown_pct']:.3f}|{m['final_value_cny']}|{m['total_fees_cny']}|")
    report += ["", "主比较仅改变区域13条与扩展19条的候选池，现金流、费用处理和事件账本相同。国证/中证机器人均保留。",
        "固定核心含相同低位增配和防御规则。631比较从v1.5/v11读取权重与路由，在同一新账本执行，非旧6211脚本复跑。",
        "历史费用/限额、QDII发布与到账时间为版本化反事实；未知区域容量仅研究假设1000元/日。",
        "使用当前筛选基金池回放过去，存在选择及存续偏差，不是样本外。分红采用已归档现金事件，无再投资；无严格历史可见性。",
        "单位净值仅在真实观测日期成交；估值沿用最近观测并披露年龄，信号延迟且必须有200个完整收益观察。",
        "短债15%~35%和核心60%为管理参考，并非该现金流机制保证的每日硬权重；报告另列实际风险与现金拖累。",
        "详细滚动、容量、发布/到账、波动门槛及共享限额敏感性见summary.json；压力情景不附发生概率。",
        "",f"确定性重跑：通过。压力结果：{json.dumps(risk['summary'],ensure_ascii=False)}。"]
    (out/"report.md").write_text("\n".join(report)+"\n")
    print("COMPLETE "+str(out),flush=True)


if __name__=="__main__":
    main()
