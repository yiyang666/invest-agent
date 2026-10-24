# ADR-0046：Web 经 Tailscale 私网访问

- 日期：2026-10-21
- 状态：有效

用户在另一设备上使用 Mac mini 的 Tailscale IPv4 访问投资工作台。原服务只监听回环地址，且没有 Tailscale 转发，所以远端 8765 无法连接。

Web 继续只监听 `127.0.0.1:8765`。Tailscale Serve 使用私网 TCP 端口转发，不开启 Funnel 或公网端口映射。启动时通过 `--allowed-tailnet-host` 仅加入本机的 Tailscale IPv4；该参数必须处于 `100.64.0.0/10`。现有同源 Origin 校验继续适用，其他 Host 拒绝。SSH 本地转发仍可使用。

Tailnet 中被授予访问此设备的其他成员也能读取持仓和使用本地配置页；因此此模式仅适用于用户控制的私有 Tailnet。未来若开放公网或多人访问，须先增加身份认证和更严格的凭证管理，不能直接复用此转发。
