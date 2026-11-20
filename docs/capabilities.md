# 系统能力与接口目录

本文件是新会话确认能力边界的权威入口。它回答三个问题：系统已经会什么、Agent应优先调用什么、哪些能力尚未接通。聊天中的临时描述不能覆盖这里、`AGENTS.md`、投资政策或代码测试。

## 1. 能力是怎样串起来的

```text
公开基金源 / 爱基金只读账户 / 已审查市场数据MCP
                    ↓
          原始归档、脱敏、质量门禁
                    ↓
              本地SQLite校验仓
                    ↓
       指标 → 策略 → 回测 → 独立风控
                    ↓
       决策报告 → 人工批准 → 受控申购
                    ↓
              对账 → 四层归因
```

- **CLI / Python模块**是确定性能力：负责取数、计算、校验、状态机和产物哈希。
- **项目级 Skill**是Agent操作规程：负责把自然语言意图路由到正确CLI，并约束来源、安全和解释方式。
- **MCP**是外部能力入口：可做受控即时查询或原始采集；远端返回不能越过本地数据门禁直接进入策略、风控或交易。
- **LLM/Agent**负责编排、解释、发现缺口和呈现冲突；不在提示词里临时计算金额、改策略数字或绕过风控。

## 2. 功能层接口

| 层 | Python入口 | CLI / 脚本入口 | 主要输入与输出 | 网络或外部副作用 |
|---|---|---|---|---|
| 账户快照 | `invest_agent.domain.portfolio` | `scripts/capture_portfolio_snapshot.py` | 爱基金只读账户 → 脱敏`PortfolioSnapshot` | 只读账户；输出仅进`data/private/` |
| 数据采集 | `invest_agent.data` | `python -m invest_agent.data.cli` | 公开响应/授权CSV → 原始批次、质量报告、本地SQLite | 采集命令可联网；不运行策略或交易 |
| 数据同步 | `invest_agent.data.sync` | `python -m invest_agent.data.sync_cli` | 配置基金全集 → 增量请求、发布/拒绝报告 | 可联网；失败不发布、不补模拟值；自动触发统一走维护CLI |
| 市场数据 | `invest_agent.market_data` | `python -m invest_agent.market_data.cli` | 股叉叉、金十精选报价/欧日发布、公开全A聚合、FRED及本地基金代理 → 隔离市场表 | 采集可联网；正式计算只读本地表 |
| 全球市场状态 | `invest_agent.market_regime` | `python -m invest_agent.market_regime.cli` | 本地市场表 → 七轴状态、覆盖率、置信度、缺失能力和证据哈希 | 纯本地只读；`research_only`；不预测、不生成信号或订单 |
| 统一维护 | `invest_agent.automation` | `python -m invest_agent.automation.maintenance_cli`；Codex任务`Invest Agent 数据更新总控` | 基金与市场数据的日/周/月/季作业 → 固定会话中的单一汇总报告 | 可联网；Agent不决定频率或写库；不运行策略、报告或交易 |
| 指标 | `invest_agent.metrics` | `python -m invest_agent.metrics.cli` | 本地净值/快照 → 收益、波动、回撤、相关性、市场状态 | 纯本地只读 |
| 策略 | `invest_agent.strategies` | `python -m invest_agent.strategies.cli` | 版本化规格+时点数据 → 定投计划或研究信号 | 纯本地；不生成真实订单 |
| 回测 | `invest_agent.backtest` | `python -m invest_agent.backtest.cli` | 场景、规格、本地数据 → 账本、路径指标、对比报告 | 纯本地；`research_only` |
| 风控 | `invest_agent.risk` | `python -m invest_agent.risk.cli` | 组合/情景 → 压力损失、门禁、否决 | 纯本地；拥有否决权 |
| 决策 | `invest_agent.decision` | `python -m invest_agent.decision.*_cli` | 注册策略、快照、证据 → 月度包、报告、解释、Manifest | 纯本地；默认零订单 |
| 批准与执行 | `invest_agent.approval`、`invest_agent.execution` | `python -m invest_agent.execution.mock_cli`；受审查`aijijin` CLI | 精确摘要 → 一次性批准、提交状态与对账 | mock无网络；真实申购逐笔确认，不能自动提交 |
| 归因 | `invest_agent.attribution` | `python -m invest_agent.attribution.cli` | 现金流/组合/袖套/消融证据 → 归因与生命周期状态 | 纯本地；不生成订单 |

### 2.1 数据CLI

`invest_agent.data.cli`：

- `init-store`：创建本地SQLite结构；
- `ingest-csv`：归档并导入授权净值CSV；
- `collect-akshare-eastmoney`：东财历史净值与分红；
- `collect-akshare-ths-metadata`：同花顺基金元数据；
- `collect-akshare-ths-daily`：同花顺指定日期净值抽检；
- `collect-penghua-official`：鹏华基金公司公开净值；
- `replay-akshare-ths-daily`、`replay-eastmoney-distributions`：从不可变原始批次重放；
- `crosscheck-nav`：跨来源冲突检查，不静默选值；
- `inspect`：检查批次和质量状态。

`invest_agent.data.sync_cli`负责基金全集增量同步，支持`--dry-run`。基金全集由政策基金、当前可购路由、研究候选和真实持仓合并；不支持交易的基金不会进入购买候选，但已有持仓仍会更新净值。

`invest_agent.data.identity.FundIdentityRegistry` 只读已发布的基金身份元数据与显式事故隔离目录。6211 内核生成建议前核对代码及名称；隔离基金不能因改名自动恢复准入。Web 将受影响旧清单和回测标为失效，保留历史反馈。2026-10-22 的012321事故处理及卫星新增建议暂停状态见 [ADR-0049](decisions/ADR-0049-fund-identity-quarantine.md)。

当前卫星观察池保留19条C类路线，另2只科技对照与1只卫星产业前瞻，共22个代码。同一行业允许多个产业链、地域或指数风格方向并列观察；国证机器人020894与中证机器人014881均保留，只对同一基金A/C去重。6条全球/港股路线已核验当轮日容量≥1000元，13条区域路线额度待确认。行业总暴露在后续组合层评估；仅因行业相同或可能重叠不足以删除观察标的。费用与身份门禁、历史留存及实际持仓同步继续有效。2026-10-23按用户选择以1200元资金垫运行内核，并恢复统一19条本地研究评分；评分要求身份通过、至少201条净值且最新净值不超过7个日历日。渠道资格与评分分列，评分恢复不自动解除卫星申赎建议门禁或开启交易；运行开关见`config/6211_runtime_policy_v1.json`。研究回测仍通过独立冻结规格运行。见 [修订记录](../strategies/proposals/satellite_pool_consolidation_2026_10_22.md)与[ADR-0051](decisions/ADR-0051-6211-frozen-pool-research.md)。

`invest_agent.market_data.cli`提供：

- `probe`：只做schema发现，先归档但不发布；
- `collect`：原始先归档，再标准化、质量门禁并写入隔离市场数据表；
- `replay`：从不可变批次重放；
- `publish-fund-proxies`、`replay-fund-proxies`：把本地已校验指数基金净值发布为显式趋势代理；
- `collect-fred`、`replay-fred`：采集和重放允许列表内的FRED个人研究序列（NFCI、NASDAQCOM、NASDAQ100）；
- `collect-sse-indices`、`collect-cnindex-indices`及其`replay-*`：上交所上证指数/科创综指、国证指数创业板指的日终原始归档、校验与入库；
- `collect-guchacha-breadth`、`replay-guchacha-breadth`：采集和重放股叉叉公开总览页的全A股聚合宽度，显式保留未分类证券与分母口径；
- `collect-jin10-quotes`：采集精选跨资产报价，只发布价格与涨跌幅，不发布单位不明的成交量；
- `collect-jin10-calendar`、`replay-jin10`：归档本周财经日历，只发布映射明确的欧日关键宏观值与预期差，并支持重放；
- `collect-sse-breadth`、`replay-sse-breadth`：采集和重放上交所公开日终横截面，排除B股后发布沪市A股宽度；
- `init-store`、`inspect`：初始化和检查批次/序列覆盖。

`invest_agent.automation.maintenance_cli`把原有基金净值同步与市场数据合并为一个任务注册表：`plan`只读预览，`run-due`运行到期作业，`run-job`诊断单个作业，`run-bootstrap`执行一次性历史回填。日、周、月、季频率由确定性代码判断；一个Codex heartbeat在固定会话触发并解释结果，不由多个会话分别维护。launchd仅保留为未启用备用，不能与Codex总控并行。

`market-data-collect`不是定时任务专属Skill。Agent可用它手工检查本地市场仓、采集并留存一份正式证据、重放原始归档、诊断单项作业或操作统一维护。一次性即时市场问答先由`market-context-research`判断证据模式：允许列表内且不进入正式分析时可即时查询；需要影响策略、风控、报告、归因或调仓建议时，再转入`market-data-collect`归档和发布。当前个股行情工具未纳入股叉叉允许列表，因此“查看茅台现价”不属于现有市场数据链路的已接通能力。

`invest_agent.market_regime.cli`从本地隔离表生成`GlobalMarketStateSnapshot`。当前v0.5冻结趋势、估值、宏观增长、流动性/利率、风险压力、市场宽度、拥挤/资金流七轴；缺失轴计入分母而不是静默删除。中港美欧日趋势与平均回撤使用显式基金代理，NFCI补美国金融条件，股叉叉全A聚合补中国宽度，美国非农与失业率历史分位补就业周期，31行业综合拥挤中位数补定位轴。日本估值、欧洲/日本增长周期、全球宽度和跨市场资金流仍缺。覆盖低于60%返回`insufficient_evidence`，正式资格还要求至少80%覆盖、全部严格点时和两个独立来源。该CLI与基于基金NAV的`metrics market-state`是两个不同对象。

### 2.2 指标CLI

6211新池研究入口为`.conda-env/bin/python scripts/run_6211_pool_research.py`，当前默认读取`strategies/specs/research/cashflow_6211_v2_1_1_buffer_research.json`，统一全球19条C类路线、核心A/C独立可购，不再做区域拆分。当前补充实验只比较1200/2000元期初及常设资金垫，复用上一轮冻结SQLite和费用，单列新增800元本金；输出私有日账本、交易与重放校验。旧规格保留供显式历史重放，研究未登记为正式策略，也不解除旧012321证据隔离。见[ADR-0051](decisions/ADR-0051-6211-frozen-pool-research.md)及[资金垫评审](../strategies/proposals/6211_buffer_1200_2000_review_2026_10_23.md)。

`invest_agent.metrics.cli`子命令：

- `fund`：区间收益、年化收益/波动、最大回撤及修复；
- `correlation`、`rolling-correlation`：共同交易日相关性；
- `portfolio`：当前权重组合风险代理与集中度；
- `market-state`：只使用截止日以前数据的可解释市场状态；
- `drawdown-event-panel`：多基金回撤事件面板。

指标只读本地校验仓，不在计算时调用网页、AKShare、MCP或账户API。

### 2.3 策略与回测CLI

`invest_agent.strategies.cli`当前提供：

- `dca-plan`：目标缺口定投、三次扣款、限额多日/跨月队列；
- `trend-rs-signal`：新增资金趋势与相对强弱研究信号；
- `drawdown-add-signal`：回撤预算加仓研究信号。

`invest_agent.backtest.cli`当前提供：

- 场外语义：`subscriptions`、`valuations`、`local-dca-research`；
- 稳健性：`sensitivity-matrix`、`rolling-windows`、`candidate-compare`；
- 既有策略比较：`trend-robustness`、`drawdown-compare`、`drawdown-robustness`、`sleeve-drawdown-compare`；
- 公平比较：`pair-cashflow-compare`、`same-universe-compare`。

引擎显式模拟申购费、T+确认、在途现金、份额、单位净值估值、分红、限额、共享额度、多路由和跨月队列。它没有通用高频、杠杆、衍生品或任意卖出择时引擎。

`scripts/research_cashflow_6211.py` 是独立离线研究入口：核心每月3000元仅作对照假设，管理预算0/1000/2000；比较核心红利、卫星5%/10%与RSI新增资金准入。复用事件引擎，预算只进入防御与卫星缺口；不预测实际高级定投金额，不包含赎回，不接入Web或真实执行。规格与证据见 `strategies/proposals/cashflow_6211_protocol_v0_2_0.md`，结果保持 `research_only`。

### 2.4 风控、决策与报告CLI

- `invest_agent.risk.cli stress`：确定性压力情景与组合风险否决；
- `invest_agent.decision.cli validate-registry/build`：验证策略注册表并组合时点信号；
- `monthly_cli`：生成非执行月度决策包；
- `report_cli`：生成证据绑定的JSON/Markdown研究报告；
- `explanation_cli`：生成并验收不篡改数字的解释；
- `pipeline_cli`：按“决策包→报告→解释→验收→Manifest”运行离线流水线；
- `brief_cli`：从当月已通过且哈希匹配的 Manifest/报告生成一页结论；
- `replay_cli`、`closure_cli`：安全故障重放与阶段审计。

### 2.5 批准、交易和规则核验

项目批准/执行层实现了15分钟一次性精确批准、关键字段变化失效、SQLite原子额度门禁、`submitting/unknown/reconciled`状态机和未知状态先对账。

爱基金`aijijin` CLI提供：

- 账户与订单只读：`holding`、`trade`；
- 当前规则只读：`fund fee-rule`、`fund subscribe-init`、`fund redeem-render`；
- 外部写操作：`fund buy`、`fund redeem`及撤单命令。

当前项目只开放逐笔受控申购。赎回、撤单、无人值守提交和异常自动重试仍关闭；真实写操作不能由研究Skill、策略、回测或MCP触发。

### 2.6 归因CLI

`invest_agent.attribution.cli`子命令：

- `cashflow`：本金、投资损益、费用、现金拖累、Modified Dietz与链接TWR；
- `matched`：候选与631的同期间、同现金流比较；
- `sleeves`：单期Brinson配置、选择、交互效应；
- `waterfall`：运行前冻结的策略消融瀑布；
- `lifecycle`：继续观察、阻断、修订、风险否决或人工评审。
- `buy-only-sleeves`：对无赎回、无期末在途的研究回测做袖套终值损益与现金守恒审计；不冒充多期Brinson或袖套TWR；
- `traffic-light-events`：只读冻结月度信号和本地累计净值，计算其后1/3/6个月相对防御资产表现；未来收益只用于评价，不能回填信号。

资产池或长期权重变化只能标记为`total_policy_outcome`；只有同资产、同路线和同现金流控制下的增量才可标记为`signal_effect`。

## 3. 项目级 Skills

| Skill | 何时触发 | 首选能力 | 硬边界 |
|---|---|---|---|
| `fund-data-collect` | 补数、同步、检查批次或数据质量 | 数据采集/同步CLI | 原始先归档；失败不补模拟数据；不交易 |
| `fund-metric-calc` | 收益、波动、回撤、相关性、持仓风险 | 指标CLI | 只读本地校验仓，不现场联网 |
| `design-fund-strategy` | 新策略、新基金、新袖套、对比631、策略回测 | 提案→发现→规格→测试→回测→归因 | `research_only`；结果后改参必须新版本 |
| `market-context-research` | 指数估值/权重、利率、汇率、两融、宏观、行业拥挤、金十事件检索、跨资产即时状态及全球市场状态 | 按用途选择即时查询、证据快照、本地历史或`market_regime`快照 | 不预测市场；正式结论不得直接引用未归档MCP响应 |
| `market-data-collect` | 市场数据刷新、回填、重放、金十精选报价/欧日宏观、质量检查或定时任务 | 市场数据CLI与统一维护CLI | 原始先归档；严格允许列表；不生成策略或订单 |
| `verify-fund-trading-rules` | 可购/限额/申赎费/到账/赎回档位 | 爱基金CLI只读预检优先 | 不用买入试单取数；不保存账户原始响应 |
| `thsfund` | 持仓、钱包、订单、申购/赎回/撤单意图 | 受审查`aijijin` CLI | 写操作逐笔确认；项目政策优先；禁止自动升级 |

Skill位于`.agents/skills/`。第三方`thsfund`与SDK固定为已审查的0.2.1版本；项目自建Skill可根据真实跑偏案例继续迭代。

## 4. 当前项目MCP

当前股叉叉使用项目级连接，金十使用已安装的用户级连接。金十已完成精简能力审查、本地适配和统一日频采集验收：

| MCP | 已允许工具 | 状态 | 当前用途 |
|---|---|---|---|
| 股叉叉 `guchacha` | `list_datasets`、`get_index_valuation`、`get_index_weight`、`get_index_forward_pe`、`get_industry_crowding`、`get_market_series`、`get_macro` | 已注册；Bearer环境变量认证；raw-first适配器与隔离本地表已实现 | 即时市场背景或`research_only`证据采集；不进入交易运行时 |
| 金十 `jin10` | 正式采集：`get_quote`、`list_calendar`；即时研究：`search_flash`、`search_news`、`get_news` | 用户级连接及raw-first链路已实测；精选报价与财经日历已纳入统一工作日总控 | 跨资产即时状态、欧日关键宏观发布和事件解释；分钟线/全量资讯流关闭 |

即时问答可以直接调用允许工具但不持久化，也不能复用为正式证据。进入策略、风控、报告、归因或调仓建议的数据必须经原始归档、schema/日期/单位/完整性检查后写入隔离市场表；缺少独立第二来源时保持`research_only`，不能成为硬门禁。股叉叉和金十均未接入交易；新会话若不显示MCP工具，应使用已审查的本地CLI/数据仓或重新加载项目，不能假装调用成功。

Codex自身提供的浏览器、网页、文档等通用工具属于运行环境能力，不等于本仓库已接入的投资数据MCP。

## 5. 当前没有的能力

- 免费实时基金持仓穿透或基金经理实时调仓；
- 全渠道、全历史的精确费率、限额和到账规则；
- 新闻驱动的短线预测器；
- 任意卖出择时、场内高频、杠杆或衍生品交易；
- 无人值守真实交易；
- 已满12个月的严格前瞻策略晋级证据；
- `xalpha`、`cjquant`的当前运行时集成。它们曾作为方案参考，但现有回测由项目自己的场外事件引擎承担。
- 获得行情复制许可的全球官方指数价格、A股宽度、VIX和跨市场资金流采集器；v0.2仅有显式基金趋势代理与NFCI，仍会报告这些缺口。

## 6. 新会话复用协议

新Agent开始工作时应先阅读`AGENTS.md`规定的权威文件，并做到：

1. 先在本目录确认已有CLI/Skill/MCP，不重复造轮子；
2. 基金数据不足时走`fund-data-collect`；市场背景走`market-context-research`，需要正式证据时转`market-data-collect`；
3. 计算、回测、风控和归因只读通过门禁的本地数据；
4. 动态交易规则走`verify-fund-trading-rules`，爱基金CLI优先；
5. 新策略走`design-fund-strategy`，冻结规则后再回测；
6. 策略结果走`invest_agent.attribution`，不得把本金或资产池变化冒充alpha；
7. 明确报告数据截止日、证据等级、尚未接通的能力和是否产生外部副作用。

如果Agent声称“系统没有这个能力”，应先让它检查本文件和对应`--help`；如果它要改用网页手工计算，也应先解释为什么现有确定性接口不适用。

## 7. 本机 Web 工作台

“策略回测”提供搜索基金、月供与权重配置、新增资金补低配/固定比例分配、离线执行、保存加载实验与最多六组净值叠加。直接复用既有事件回测引擎和净值质量门禁，所有实验保持 `research_only`；实验独立保存到私有 SQLite，不改变真实持仓或登记策略。规则与限制见 [使用说明](local-web.md#策略回测-v10) 和 [ADR-0039](decisions/ADR-0039-web-backtest-experiments.md)。

“6211 试运行”提供核心定投计划的本机人工登记、已归档当月渠道交易汇总核对、最新已确认持仓比例、卫星候选基金本地研究评分与行业背景。登记追加修订保存在私有 SQLite；只读交易事实由持仓快照携带，缺当月归档时页面不填造数据。当前激活版本由 `config/6211_runtime_policy_v1.json` 指定，为 `cashflow_6211@2.3.3`，规格和回测独立绑定；旧版本保留历史记录。工作日08:30早盘任务运行 `scripts/run_6211_daily_kernel.py --json`，自动归档并同步Web清单，随后核验同步结果；不自动交易、不发飞书消息。工作日23:00总控独立负责数据维护、不发飞书；08:40推送市场回顾、基金及系统运行、系统建议（不再推送持仓/收益表）。页面不能读取爱基金完整定投计划设置、修改同花顺计划或提交交易。详见 [使用说明](local-web.md#6211-试运行核心定投登记)、[ADR-0041](decisions/ADR-0041-manual-core-dca-web-registry.md)、[ADR-0047](decisions/ADR-0047-single-nightly-data-controller.md) 与 [ADR-0048](decisions/ADR-0048-kernel-6211-human-feedback-journal.md)。

`scripts/run_local_web.sh` 启动仅监听 `127.0.0.1:8765` 的本机看板：监控基金、分类、带区间收益率的业绩走势、基于本地已发布净值确定性计算并与同花顺多基金样本核对的13期简单RSI、每日持仓快照、策略库、宏观市场、更新状态与接口配置。数据视图只读本地仓；“接口配置”只允许将股叉叉和金十市场令牌写入权限受限的 `data/private/market_credentials.sqlite3`，状态接口只返回存在与否。维护和金十刷新脚本直接从该库取得令牌，仍只运行受审查采集链。网页没有交易、账户写入或模型接口。RSI与跟踪指数PE TTM五年估值分位是两类指标；当前网页只提供前者。持仓由统一维护的 `portfolio_daily` 作业调用已审查只读 CLI，脱敏后写入 SQLite。详见 [使用说明](local-web.md)、[ADR-0034](decisions/ADR-0034-local-readonly-investment-web.md)、[ADR-0036](decisions/ADR-0036-manual-market-quote-refresh.md) 与 [ADR-0045](decisions/ADR-0045-project-local-market-credentials.md)。

`invest_agent.market_credentials` 是项目私有市场令牌的固定采集入口。它只为统一维护 CLI 和金十精选报价采集提供环境变量；不接受网页传来的命令、基金代码或账户操作。爱基金凭证不由此模块读取。


2026-11-11通知修订：工作日23:00只运行数据维护、不再推送；08:40自2026-11-17改为市场回顾、基金及系统运行、系统建议，不再发送持仓/收益表。准备入口为 `scripts/morning_brief_context.py`，发送为 `scripts/send_morning_brief.py`，均不重算核心或修改策略。晚间旧发送入口仅支持dry-run。见[ADR-0053](decisions/ADR-0053-unified-morning-portfolio-brief.md)。


## 2026-11-16：早报新闻与官方发布监听

- `python -m invest_agent.market_events morning`：早报固定取材入口，金十A股收评、美股收盘及全球财经早餐三路定向检索，生成D.news.json。只保存选中收盘快讯及早餐市场片段，失败明确降级，不抓全量流。新闻候选经Agent独立核查和原有events门禁后才能进入早报；证据哈希绑定准备/发送检查。
- 美联储RSS监听是Mac mini上独立的OpenClaw任务，代码/测试/状态位于 `~/.openclaw/workspace/scripts/fed-watch/`，以系统Python运行；不属于本项目能力或维护总控，不依赖投资数据库、项目包或Conda。此处仅记录外部任务位置，维护见其README及[ADR-0056](decisions/ADR-0056-external-fed-watch-ownership.md)。
- 原项目Skill中“金十新闻仅即时研究”的旧限定在本次用户授权范围内扩展为最多三路固定早报检索；禁止工具与数值发布边界保持有效。Trading Economics经调研有授权费用，用户决定不接入。详见[ADR-0055](decisions/ADR-0055-bounded-news-and-fed-watch.md)。

2026-11-17需求以[ADR-0057](decisions/ADR-0057-three-part-morning-brief.md)及[市场回顾能力审查](integrations/morning-market-recap-review.md)为准：市场缺口允许Agent少量公开联网补充并归档，但不修改内核数据刷新或量化规则。
