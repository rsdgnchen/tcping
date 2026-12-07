# tcping

单文件 Python TCP 端口探测工具，无第三方依赖、无编译。

- 自己构造 DNS A/AAAA 查询，直接问 `223.5.5.5` / `119.29.29.29`
- 用标准库 `socket` 做 TCP connect 并计时
- 首行、统计标题、丢包行、last success/failure 时间：白色
- 探测行延迟配色：`<100ms` 绿，`100-399ms` 黄，`>=400ms` 红
- `successful` 数值绿色，`unsuccessful` 数值红色
- `rtt min/avg/max` 标签白色，三个值分别按各自延迟着色
- `-L` 列出网卡；`-I/--interface` 或 `TCPING_INTERFACE` 把 socket 绑到物理网卡，绕过 Clash/mihomo TUN（半自动，不自动猜）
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
tcping -L
tcping -I 20 github.com 443 -c 4
TCPING_INTERFACE=eth0 tcping github.com 443 -c 4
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
| `-L/--list-interfaces` | 列出本机网卡（调用系统命令，不自动选择） |
| `-I/--interface VALUE` | 绑定网卡：ifIndex 或接口名；默认不绑定，可用 `TCPING_INTERFACE` 固定 |
| `--no-interface` | 等价于 `--interface none` |
| `--color auto\|always\|never` | 颜色模式（默认 auto） |
| `--no-color` | 关闭颜色 |
| `-h/--help` | 帮助 |
| `-v/--version` | 版本 |

颜色默认只在 TTY 下开启；管道、`-j`、`NO_COLOR=1`、`TERM=dumb` 自动关闭。

注意：`-i` 是 interval（间隔），`-I` 是 interface（网卡），大小写不同。

## 本地 TUN：半自动指定网卡

TUN 按路由接管所有进程；`--dns` 只换 DNS 服务器，不换出口，所以不指定网卡时
探测会被 mihomo 在本机接住，RTT 稳定在 `0.5ms` 左右。tcping 不再自动猜网卡：
用 `-L` 查一次，然后 `-I` 或 `TCPING_INTERFACE` 指定。

查：

```bash
tcping -L
```

`-L` 直接调用系统命令，只输出精简信息，不会 dump 整张路由表：

- **Windows**：`netsh interface ipv4 show interfaces`，直接输出
  `Idx / State / Name`，通常 1 秒内；需要 IP/网关时用
  `Get-NetIPConfiguration` 或 `ipconfig` 另查。
- **Linux**：`ip -br addr` + `ip route show default`。
- **macOS**：`ifconfig -l` + `route -n get default`。

选**有局域网 IP + 默认网关**的物理网卡，排除 `Mihomo`、`Wintun`、`WSL`、`VPN`。

指定：

```powershell
tcping -I 20 github.com 443 -c 4          # Windows：ifIndex
```

```bash
sudo tcping -I eth0 github.com 443 -c 4   # Linux：接口名
sudo tcping -I en0 github.com 443 -c 4    # macOS：接口名
```

- Windows 不需要管理员；Linux 的 `SO_BINDTODEVICE` 需要 root/CAP_NET_RAW；
  macOS 的 `IP_BOUND_IF` 权限不足时加 `sudo`。
- `-I` 只影响 tcping 自己，TUN 对其他程序不变。

固定（推荐每台机器配一次）：

```powershell
setx TCPING_INTERFACE 20
# 清空（用户环境变量；重开终端生效）
[Environment]::SetEnvironmentVariable("TCPING_INTERFACE", $null, "User")
Remove-Item Env:TCPING_INTERFACE -ErrorAction SilentlyContinue
```

```bash
export TCPING_INTERFACE=eth0   # 写进 ~/.bashrc / ~/.zshrc
export TCPING_INTERFACE=en0    # macOS
unset TCPING_INTERFACE         # 清空当前会话，并删除 profile 里的 export 行
```

优先级：`-I/--interface` > `TCPING_INTERFACE` > 不绑定。
不设置时 tcping 走系统路由，可能被 TUN 接住。

自己查（`-L` 不可用时）：

Windows：

```powershell
Get-NetAdapter | Select-Object Name, InterfaceDescription, ifIndex, Status
Get-NetIPConfiguration |
  Select-Object InterfaceAlias, InterfaceIndex,
    @{n='Gateway'; e={$_.IPv4DefaultGateway.NextHop}}
```

Linux：

```bash
ip -br addr
ip route show default
```

macOS：

```bash
route -n get default
ifconfig
```

其他说明：

- 回环目标（`127.0.0.1`/`::1`）自动跳过绑卡。
- 公司网络本身不允许直连时，超时就是真实结果。
- `tcping.exe` 需要重新打包，或从 CI 的 `tcping-windows` artifact 下载：

  ```powershell
  pip install pyinstaller
  pyinstaller --onefile --name tcping tcping.py
  ```

- 绑卡只解决 TUN 接管，不解决 DNS 污染：公司内网用公司 DNS 或直接传真实 IP。
- Clash 开「严格路由」时，Windows WFP 可能拦掉非 TUN 网卡的 53 端口；
  关掉严格路由，或改用真实 IP 测 TCP。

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
优先用上面的 `-I` 或 `TCPING_INTERFACE`。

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
  如果所在网络把普通 UDP DNS 劫持成 fake-ip，脚本会提示 `fake-ip`，请换用可信 DNS/真实 IP、用 `-I`/`TCPING_INTERFACE` 绑物理网卡，或在网关机器上运行。
- 在代理网关的 NixOS 配置中，脚本会被包成 UID 990 的 `tcping`；
  这个独立仓库同时给 PC / 树莓派等客户端 curl 安装用。
- NixOS 部署侧按 commit 固定引用本仓库的 `tcping.py`（`fetchurl` + sha256），
  不再复制文件；升级时只需更新引用地址和 hash。

## License

MIT，见 [LICENSE](LICENSE)。
