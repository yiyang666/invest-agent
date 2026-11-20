# ADR-0058：仓库精简，只保留631基准与6211 v2.3.3

- 日期：2026-11-20
- 状态：用户要求，已实施

## 决定

策略注册表只保留 `dca_baseline@1.5.0`（631比较基准与个人目标）和 `cashflow_6211@2.3.3`（当前人工复核试运行）。以下内容从代码、配置、测试和文档中移除，历史可从 Git 恢复：

- 研究对照/候选策略：`new_money_trend_rs`、`drawdown_budget_add`、`sleeve_drawdown_recovery`、`hierarchical_risk_budget_valuation`（含卫星红绿灯、逆波动风险预算及同宇宙比较）；
- 依赖上述策略的旧月度决策流水线（决策包、证据报告、解释验收、Manifest、一页结论、故障重放、Phase 4 收口审计）；
- 6211 v0.2–v2.3.2 规格、评审报告与导出脚本，631 v1.0–v1.4 旧规格；
- Phase 6/7/8 阶段审计快照，以及已被取代或失效的 ADR-0017、0021、0024、0033、0037、0040、0044；原与 ADR-0049 重号的“早盘解读独立运行”并入 ADR-0053。

`invest_agent.backtest.local_research` 只保留 `fixed_weights`、`target_gap`、`revalidated_target_gap`、`broker_core_residual` 模式；两项通用分配函数移入 `strategies/dca.py`，计划标签改用实际策略规格身份。

## 不变

6211 每日内核、早报、Web 工作台、数据维护、受控申购批准与执行门禁、归因引擎和安全不变量均不改变。分层策略的两份 proposal TOML 仅作为 `design-fund-strategy` Skill 的测试样例保留。

## 验证

全量单元测试通过（唯一失败为既有的实时净值依赖用例 `test_issue1_held_non_candidate_share...`），各 CLI `--help` 可加载，Web 策略库与回测目录只显示上述两项。
