# 架构决策摘要

本文件合并早期ADR，保留仍影响系统行为的决策。详细实现由代码、配置、测试和策略注册表证明；旧阶段讨论不再作为权威来源。

| ID | 状态 | 决策 |
|---|---|---|
| ADR-0001 | 有效 | 真实交易逐笔、一次性、精确批准；状态未知先对账 |
| ADR-0002 | 有效 | 第三方Skill和SDK项目级隔离、固定版本与哈希、禁止自动升级 |
| ADR-0003 | 有效 | Skill、Strategy、Backtest、Risk和Execution分层 |
| ADR-0004 | 已替代 | Tushare主源方案由ADR-0005替代 |
| ADR-0005 | 有效 | 本地校验仓是指标和回测唯一数据真相；AKShare只负责低频采集 |
| ADR-0006 | 有效 | 产品规则按基金和生效日版本化；缺失或冲突即阻断正式回测 |
| ADR-0007 | 有效 | 单位净值用于交易/估值，分红显式建模，累计净值不重复计收益 |
| ADR-0008 | 有效 | 允许显式反事实场景做相对研究，但不得冒充历史真实规则 |
| ADR-0009 | 有效 | 样本外必须前瞻冻结；已参与选型的历史不能改名为样本外 |
| ADR-0010 | 已替代 | 60/35/5候选已由用户撤回，当前政策恢复631 |
| ADR-0011 | 有效 | 策略注册表是决策层唯一策略入口，规格和证据必须校验哈希 |
| ADR-0012 | 有效 | 快照/市场数据陈旧、来自未来或631权威失效时失败关闭 |
| ADR-0013 | 有效 | 631配置锚点、定投比较基准和战术覆盖是三个独立概念 |
| ADR-0014 | 有效 | LLM只能解释锁定证据，不能改数值、造信号、预测或生成订单 |
| ADR-0015 | 有效 | 月度流水线Manifest最后发布，中间产物不代表完整成功 |
| [ADR-0016](ADR-0016-purchase-route-pool.md) | 有效 | QDII购买候选只收开放/限购路由；研究参考与已有持仓监控独立 |
| ADR-0017 | 已移除 | 基金代码复用不代表历史身份连续；原合同边界核验方案已由固定历史窗口替代 |
| [ADR-0018](ADR-0018-promote-executable-631-v1-5.md) | 有效 | 可购买路线的631 v1.5成为唯一比较基准与个人目标；国内成长采用019861并重置样本外时钟 |
| [ADR-0019](ADR-0019-phase6-mock-approval-gate.md) | 有效 | Phase 6先实现隔离的mock审批门；精确摘要、15分钟一次性批准和未知状态对账均失败关闭 |
| [ADR-0020](ADR-0020-phase6-draft-and-persistent-approval.md) | 有效 | 仅冻结且风险合格的计划可生成mock草案；批准以SQLite原子一次性消费且不存敏感明文 |
| ADR-0021 | 有效（全文已移除，以本摘要为准） | Phase 6收口；批准与提交中状态原子落库，重启残留转未知并强制对账 |
| [ADR-0022](ADR-0022-phase7-controlled-live-entry.md) | 提议 | Phase 7可开始接入，但真实申购仍须当轮预检、精确摘要和逐笔最终确认 |
| [ADR-0023](ADR-0023-phase7-controlled-purchase-activation.md) | 有效 | Phase 7仅启用逐笔受控申购；首笔最多500元，赎回、撤单和自动重试继续关闭 |
| ADR-0024 | 已移除 | 赎回先作为隔离的研究回测基础设施；先测买入版，再以最小卫星退出版本做增量比较 |
| [ADR-0025](ADR-0025-phase7-closure.md) | 有效 | Phase 7逐笔受控申购收口；摘要批准、额度、提交中状态和未知对账持久化，自动提交仍关闭 |
| ADR-0026 | 有效 | 日常基金同步不做合同核验或待办；新基金固定回补最近三年，长历史研究另行核验 |
| [ADR-0027](ADR-0027-phase8-attribution-lifecycle.md) | 有效 | 归因采用现金流、组合、袖套和顺序消融四层契约；生命周期只触发人工评审，不自动晋级、退役或交易 |
| [ADR-0028](ADR-0028-two-tier-exploratory-fund-data-gate.md) | 有效 | 基金数据采用两级门禁：代表基金和当前只读渠道快照可进入显式反事实探索；完整合同、历史渠道与风格证据留给晋级门 |
| [ADR-0029](ADR-0029-guchacha-market-data-and-scheduling.md) | 有效 | 股叉叉按即时查询、证据快照和历史序列三层接入；一个确定性调度入口管理多频率采集，Codex只复核报告 |
| [ADR-0030](ADR-0030-global-market-state-assessment.md) | 有效 | 全球市场状态采用七轴本地快照、显式覆盖率和点时置信度；FinClaw仅参考，雪球未授权接口拒绝 |
| [ADR-0031](ADR-0031-reviewed-public-downloads-and-local-history.md) | 有效 | 公开下载和网页采集逐来源授权；允许个人研究FRED与显式基金代理，从上线日起积累严格时点历史 |
| [ADR-0032](ADR-0032-jin10-high-value-market-context.md) | 有效 | 金十只接精选跨资产报价、欧日关键宏观发布和按需事件解释；分钟线与全量资讯流关闭，环境绑定并验收后才进入统一调度 |
| ADR-0033 | 已移除 | 月度决策以一页结论为默认入口；只读取当月已通过并核验哈希的研究报告，缺失证据时失败关闭 |
| [ADR-0034](ADR-0034-local-readonly-investment-web.md) | 有效 | 本机投资工作台直接读取本地仓；视图、分类和策略状态不复制第二套业务逻辑 |
| [ADR-0035](ADR-0035-separate-nav-rsi-and-index-valuation.md) | 有效 | 基金详情把业绩走势、13期RSI净值波动与指数估值分位明确分离 |
| [ADR-0036](ADR-0036-manual-market-quote-refresh.md) | 有效 | 本机网页只允许人工触发已审查的金十精选报价采集；其余远程写路径保持关闭 |
| ADR-0037 | 已移除 | 原股叉叉与金十钥匙串方案；现由 ADR-0045 取代 |
| [ADR-0038](ADR-0038-aijijin-web-onboarding.md) | 有效 | 爱基金首次安装与设备注册可由网页引导；一次性initToken只交给受审查CLI，长期凭证仍由CLI管理 |
| [ADR-0039](ADR-0039-web-backtest-experiments.md) | 有效 | Web 实验复用事件回测；新增资金再平衡、保存对比与真实账户隔离；显式研究日期/费用假设 |
| [ADR-0043](ADR-0043-register-6211-manual-review.md) | 有效 | 6211 登记为人工复核研究候选；具体申赎通知另过规格、证据和风险门禁，自动交易不开放 |
| ADR-0044 | 已移除 | 未启用的后台凭证服务方案，由 ADR-0045 取代 |
| [ADR-0045](ADR-0045-project-local-market-credentials.md) | 有效 | 股叉叉与金十令牌存项目私有 SQLite，配置页仅回传状态，固定采集脚本直接读取 |
| [ADR-0046](ADR-0046-tailnet-web-access.md) | 有效 | Web 保持回环监听，以 Tailscale 私网 TCP 转发供本人设备访问，并显式校验 Tailnet Host/Origin |
| [ADR-0047](ADR-0047-single-nightly-data-controller.md) | 有效 | 数据更新总控工作日23:00单次触发，只做数据维护，通知已移至08:40早报（ADR-0053/0057）；6211巡检独立 |
| [ADR-0048](ADR-0048-kernel-6211-human-feedback-journal.md) | 有效 | 6211 每日清单在本机 Web 留痕；人工反馈不替代渠道交易与持仓事实 |
| [ADR-0049](ADR-0049-fund-identity-quarantine.md) | 有效 | 基金身份冲突隔离；旧清单和受影响回测失效，保留反馈与原始证据 |
| [ADR-0050](ADR-0050-grouped-satellite-observation-pool.md) | 有效 | 卫星池9大类14方向17只基金；同基金单份额，医药医疗合并大类，渠道资格当日有效 |
| [ADR-0051](ADR-0051-6211-frozen-pool-research.md) | 研究有效 | 6211新19条C类池独立冻结回测，分离信号/定价/确认/到账，旧证据隔离不变 |
| [ADR-0052](ADR-0052-freeze-6211-v2-3-dynamic-coupled.md) | 有效 | 冻结 6211 v2.3.0 动态耦合版本，后续 v2.3.1–v2.3.3 在此基础上演进 |
| [ADR-0053](ADR-0053-unified-morning-portfolio-brief.md) | 部分取代 | 08:40 合并早报与系统信号；持仓推送部分由 ADR-0057 取代，含原早报独立运行背景 |
| [ADR-0054](ADR-0054-private-web-access-and-workspaces.md) | 有效 | 本机与 Tailnet 统一访问，收敛五个 Web 工作区 |
| [ADR-0055](ADR-0055-bounded-news-and-fed-watch.md) | 部分取代 | 有限早报新闻取材；美联储监听部分由 ADR-0056 取代 |
| [ADR-0056](ADR-0056-external-fed-watch-ownership.md) | 有效 | 美联储监听归属 OpenClaw 独立工作区 |
| [ADR-0057](ADR-0057-three-part-morning-brief.md) | 有效 | 三段早盘必读，取消飞书持仓日报 |
| [ADR-0058](ADR-0058-repository-slimming.md) | 有效 | 仓库精简：注册表只保留631基准v1.5与6211 v2.3.3，移除旧策略、月度流水线与阶段审计 |

“已移除”的 ADR 原文可在 Git 历史中查阅。

## 不可妥协的结果

1. 账户和支付凭证不进入仓库、日志或报告。
2. 远端数据必须先归档、校验并写入本地仓；失败不回落到模拟值。
3. 正式回测需要真实产品/渠道规则；显式假设只能标记为研究。
4. 策略和风险由确定性代码计算，LLM没有金额或风控最终权力。
5. 自动真实交易默认关闭；当前唯一例外是逐笔精确批准的受控申购，任何关键字段变化都会使用户批准失效。

以后出现新的重大、安全或不可逆架构决定时，可新增独立ADR；普通实验结果进入机器可读产物或私有报告，不再为每个步骤创建文档。
