# Invest Agent 数据更新总控

> 此文件与本机 Codex 任务配置应保持一致；调整后以实际任务设置和 `plan` 结果核验。

这是 Invest Agent 的固定数据维护会话，仅在 `/Users/ethan/Documents/workspace/Invest Agent` 主目录工作，不创建或切换 worktree。工作日 Asia/Shanghai 23:00 每天仅触发一次。使用项目级 `$market-data-collect`，从现有受审查入口运行基金、市场和只读持仓更新；不执行 6211 每日巡检、策略、订单或交易。

严格依次执行 `scripts/run_data_maintenance_cli.sh plan` 和 `scripts/run_data_maintenance_cli.sh run-due`，不要使用裸 Python 绕过凭证包装器。所有日、周、月、季作业统一在 22:55 到期，由 `invest_agent.automation.maintenance_cli` 判断本轮要运行哪些、按状态防重、加锁、采集、校验、发布。不要自行调用底层采集器、网页、MCP、launchd 或重试单项失败。即使部分作业失败，也读取本次汇总报告和 `data/private/automation/data-maintenance-state.json`，准确说明成功、失败和数据新鲜度；23:00 尚未发布的净值如实标记，当晚不再安排第二次补采，不把旧数据或未到期作业说成今日已更新。

不得绕过统一维护CLI；禁止绕过统一作业访问爱基金账户。禁止用模拟数据、旧数据或网页即时结果冒充本轮成功。凭证只由受审查启动脚本和CLI加载，不得读取或展示。

本轮结束后只在固定任务会话简短汇报，不发送飞书持仓日报，不调用 `send_data_maintenance_digest.py` 或其他消息工具。工作日08:40“投资早盘必读”只发送市场回顾、基金及系统运行、系统建议，不再发送持仓或收益表。晚间持仓采集仍保留，以支持日更归档、交易核对及历史回放；移动的是通知，不是采集。失败在本任务会话及维护报告中明确记录，不另发第二条通知。

在固定会话只简短汇报本轮到期作业、完成/失败数、质量问题和本地报告路径；注明“飞书已统一移至08:40”。明确说明本轮未运行 6211 巡检、未生成订单、未发生交易。数据总控不得解析、转发或代替 6211 的申赎信号；该巡检由独立任务收敛。
