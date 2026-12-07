# tcping

单文件 Python TCP 端口探测工具，无第三方依赖、无编译。

- 自己构造 DNS A/AAAA 查询，直接问 `223.5.5.5` / `119.29.29.29`
- 用标准库 `socket` 做 TCP connect 并计时
- 首行、统计标题、丢包行、last success/failure 时间：白色
- 探测行延迟配色：`<100ms` 绿，`100-399ms` 黄，`>=400ms` 红
- `successful` 数值绿色，`unsuccessful` 数值红色
- `rtt min/avg/max` 标签白色，三个值分别按各自延迟着色
- Windows 默认自动选择物理网卡，绕过 Clash/mihomo TUN（`--interface` 可覆盖，`--no-interface` 可关闭）
- 检测到 `198.18.x`（mihomo fake-ip）会直接报错，不输出假结果

## 安装

```bash
curl -fSsL -o /tmp/tcping.py \
  https://raw.githubusercontent.com/rsdgnchen/tcping/main/tcping.py

sudo install -m 755 /tmp/tcping.py /usr/local/bin/tcping
tcping -v
```

需要 Python 3。内网环境可用部署文档里的 Gitea 镜像地址替换上面的 URL。

## 用法

```bash
tcping 1.1.1.1 443 -c 4
tcping github.com 443 -c 4
tcping -c 4 github.com 443
tcping -6 -c 4 2606:4700:4700::1111 443
tcping -j 1.1.1.1 53 -c 1
tcping --interface 12 github.com 443 -c 4
tcping --no-interface 1.1.1.1 443 -c 4
```

参数：

| 参数 | 作用 |
|---|---|
| `-c/--count N` | 探测次数，0 = 不限（默认 0，Ctrl+C 结束） |
| `-i/--interval SEC` | 间隔秒数（默认 1） |
| `-t/--timeout SEC` | 单次超时（默认 3） |
| `-4/--ipv4` | 只解析 IPv4 |
| `-6/--ipv6` | 只解析 IPv6 |
| `-j/--json` | JSON 输出 |
| `--dns A,B` | 自定义 DNS |
| `-I/--interface VALUE` | 绑定网卡；Windows 默认 auto，其它平台默认 none；`none` 或 `--no-interface` 关闭 |
| `--no-interface` | 等价于 `--interface none` |
| `--color auto\|always\|never` | 颜色模式（默认 auto） |
| `--no-color` | 关闭颜色 |
| `-h/--help` | 帮助 |
| `-v/--version` | 版本 |

颜色默认只在 TTY 下开启；管道、`-j`、`NO_COLOR=1`、`TERM=dumb` 自动关闭。

## Windows：绕过 Clash/mihomo TUN

TUN 是按路由接管所有进程的，`tcping` 换 DNS 服务器（`--dns`）不会改变
数据包从哪张网卡出去，所以探测仍然会被 mihomo 在本机接住，RTT 会稳定在
`0.5ms` 左右。

Windows 上默认自动选物理网卡：从 `Get-NetAdapter -Physical` 里状态为 Up
的网卡中，按 `Get-NetRoute 0.0.0.0/0` 的默认路由和 RouteMetric 选一条，
然后用 `IP_UNICAST_IF`/`IPV6_UNICAST_IF` 把 DNS 查询和 TCP 探测都绑过去。
直接跑即可：

```powershell
tcping github.com 443 -c 4
```

- 不需要管理员权限，不需要改路由表。
- 只影响 tcping 自己，TUN 仍然对其他程序生效。
- 对任意目标都通用，不需要按域名/IP 单独配置。
- 如果公司网络本身不允许直连，结果会是超时；那才是真实的直连结果。

自动选错了（多网卡/VPN）或想临时不绕过 TUN：

```powershell
# 手动指定 ifIndex（Get-NetAdapter 的 ifIndex）
tcping --interface 12 github.com 443 -c 4

# 关闭绑定，按系统路由走（会经过 TUN）
tcping --no-interface github.com 443 -c 4
```

`tcping.exe` 这类已打包的 exe 需要重新打包，或者直接用 Python 跑：

```powershell
python tcping.py github.com 443 -c 4

# 需要更新 exe 时（PyInstaller）：
pip install pyinstaller
pyinstaller --onefile --name tcping tcping.py
```

说明：

- 自动检测用 PowerShell 的 `Get-NetAdapter`/`Get-NetRoute`；公司策略禁用
  PowerShell 时会回退到系统路由并打警告，用 `--interface` 手动指定即可。
- 回环目标（`127.0.0.1`/`::1`）会自动跳过绑卡；私有网段仍会绑物理网卡，
  如果目标在 VPN 内，用 `--no-interface` 或手动指定 VPN 的 ifIndex。
- `--interface` 只解决 TUN 接管，不解决 DNS 污染。公司内网应使用公司 DNS
  或直接传真实 IP；被污染时 `--dns` 仍可能返回错误地址。
- 如果 Clash 开了「严格路由」，Windows 的 WFP 可能拦掉非 TUN 网卡的 53
  端口，导致 DNS 直连失败；此时关掉严格路由，或改用真实 IP 测 TCP。
- Linux 默认不自动绑定；`--interface auto` 会从 `/proc/net/route` 选
  默认路由的物理网卡，使用 `SO_BINDTODEVICE`，需要 root 或
  `CAP_NET_RAW`。网关上的 UID wrapper 不需要这个参数。

## 统计输出

```text
--- github.com:443 TCPing statistics ---
2 probes transmitted on port 443 | 2 received, 0.0% packet loss
successful: 2 | unsuccessful: 0
last success: 2026-12-04 00:52:17 | last failure: never
rtt min/avg/max: 92.279/96.059/99.839 ms
duration: 1.1s (2026-12-04 00:52:16 -> 2026-12-04 00:52:17)
```

`-j` 的 `summary` 包含：`sent`、`received`、`loss_percent`、`successful`、
`unsuccessful`、`min_ms`、`avg_ms`、`max_ms`、`last_success`、`last_failure`、
`started_at`、`ended_at`、`duration_s`；每个 probe 额外带 `at`。

## 远端使用（可选）

如果客户端走代理网关，本地 DNS 可能被 fake-ip/透明代理影响；想从网关的
网络位置测试时，SSH 到网关执行仍然最稳。Windows 本地只想绕过 TUN 时，
优先用上面的 `--interface`。

### SSH Host

`~/.ssh/config`（Windows：`%USERPROFILE%\.ssh\config`）：

```sshconfig
Host gateway
    HostName <gateway-ip>
    User <user>
    Port 15323
    IdentityFile ~/.ssh/id_ed25519_gateway
```

```bash
chmod 700 ~/.ssh
chmod 600 ~/.ssh/config ~/.ssh/id_ed25519_gateway
```

### 别名 / 函数

zsh / bash（`~/.zshrc` / `~/.bashrc`）：

```bash
tcd() {
  ssh -t gateway -- tcping-direct "$@"
}
```

```bash
source ~/.zshrc      # bash: source ~/.bashrc
tcd github.com 443 -c 4
```

把 `gateway` / `<gateway-ip>` / `<user>` 换成实际的 SSH Host、地址和用户名。

`-t` 会分配远端 TTY，颜色才会显示；脚本/JSON 场景不要加 `-t`。

简单 alias：

```bash
alias tcd='ssh -t gateway -- tcping-direct'
```

确定本地 `tcping` 只用于海外测试时，也可以：

```bash
alias tcping='ssh -t gateway -- tcping-direct'
```

但这样本地 `tcping` 都会从网关测，不适合测局域网设备。

### Windows

PowerShell（`$PROFILE`）：

```powershell
function tcd { ssh -t gateway -- tcping-direct $args }
```

```powershell
. $PROFILE
```

cmd：

```cmd
doskey tcd=ssh -t gateway -- tcping-direct $*
```

### JSON / 脚本

```bash
# 不加 -t，避免 PTY 影响 JSON
ssh gateway -- tcping-direct -j 1.1.1.1 53 -c 1
```

## 说明

- `tcping` 只解决 DNS/fake-ip 下的“真实 IP 解析 + TCP 探测”；
  如果所在网络把普通 UDP DNS 劫持成 fake-ip，脚本会提示 `fake-ip`，请换用可信 DNS/真实 IP、加 `--interface` 绑物理网卡，或在网关机器上运行。
- 在代理网关的 NixOS 配置中，脚本会被包成 UID 990 的 `tcping`；
  这个独立仓库同时给 PC / 树莓派等客户端 curl 安装用。
- NixOS 部署侧按 commit 固定引用本仓库的 `tcping.py`（`fetchurl` + sha256），
  不再复制文件；升级时只需更新引用地址和 hash。

## License

MIT，见 [LICENSE](LICENSE)。
