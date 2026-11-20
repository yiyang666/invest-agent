# ADR-0054：本机与Tailnet统一访问，收敛五个Web工作区

- 日期：2026-11-11
- 状态：有效（用户要求跨网络访问并精简界面）

## 访问与运行

保留Python和SQLite在Mac mini，不迁移云端站点、不复制账户数据库到云。Sites托管运行于Cloudflare Workers，不能直接挂载本机文件；迁移需要独立的数据同步或经过授权的API，当前没有必要增加这条链路。

服务仍仅绑定127.0.0.1:8765。现有Tailscale Serve TCP私网转发保持不变，支持本机loopback、显式允许的本机Tailscale IPv4与MagicDNS主机名；不允许任意域名、其他Tailnet节点Host、异源写入或公网绑定。SSH本地转发允许localhost和127.0.0.1的不同端口，所有访问路径读取同一数据仓。

私网Host配置保存在忽略的 `data/private/web_access.json`，默认启动脚本也读取，避免重启丢失访问参数。`scripts/install_local_web_service.py`安装当前用户的Web登录服务，RunAtLoad/KeepAlive负责启动及退出恢复，日志在私有目录；这不是数据维护定时任务，不启用维护的launchd备用脚本。用户须已登录，机器与Tailscale须联网；不承诺断电或未登录时可访问。

## 信息结构

8个主导航收敛为5个：总览；基金与持仓（监控、快照）；策略与建议（当日、定投与对账、卫星、策略库）；策略回测；系统（运行记录、接口、访问方式）。旧hash保持兼容，包括早报的#core_dca链接。总览三种分布合并为一个可切换卡片，移除硬编码631执行状态；当日建议不再混排计划编辑、行业雷达和全部研究说明。策略与清单按数据版本刷新，未锁定的计划草稿予以保留。

## 验收

验证localhost、127.0.0.1、Tailscale IP及MagicDNS响应200；固定/随机SSH转发Host与同源请求兼容；拒绝其他Host及异源Origin。覆盖私网配置验证、登录服务参数、旧hash导航、五个主入口、各分区卡片隔离。完整浏览器视觉验收以可用浏览器工具为准；不能将Host模拟测试冒充远端设备实际SSH拨号。
