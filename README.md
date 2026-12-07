# tcping

单文件 Python TCP 端口探测工具，无第三方依赖。自己构造 DNS 查询、直接做
TCP connect 计时，用来在代理 / TUN / fake-ip 环境里测**真实**的端口连通性和
RTT，而不是代理栈或本机回环的假延迟。

## 为什么做这个

在国内网络、公司网络和软路由环境里，普通 `ping` / `tcping` 经常测不到真实结果：

1. **系统 DNS 不可信**：可能返回 `198.18.x` 的 fake-ip，或被污染成别的地址
   （比如 `github.com` 被解析到根本不是 GitHub 的 IP）。
2. **TUN 模式接管 TCP**：所有进程的连接先被 TUN 接住，`tcping` 测到的
   是本机代理栈的握手，RTT 稳定在 `0.5ms` 左右，不是目标网络的延迟。
3. **`DIRECT` 规则不等于绕开 TUN**：TUN 客户端接住后再直连，仍然经过 TUN，
   延迟和 fake-ip 问题还在。

所以这个工具的目标很具体：**不经过代理，回答“从这台机器或网关到目标端口，
到底通不通、真实 RTT 多少”**。

两种使用模型：

| 场景 | 推荐做法 | 要指定网卡吗 |
|---|---|---|
| 软路由 / 局域网 | SSH 到网关，用 `tcping-direct`（网关 wrapper 的别名）从网关测 | 不用，网关的 UID/策略路由已处理 |
| 本机启用 TUN 模式 | 把 socket 绑到本机物理网卡 | 要，每台机器配一次 |

本机 TUN 的 bypass 在 Windows/macOS 上只能落到 socket 层（`IP_UNICAST_IF` /
`IP_BOUND_IF`），没有 Linux UID 那种系统级策略路由；所以本项目选择**半自动**：
`-L` 查网卡，`-I` 或 `TCPING_INTERFACE` 指定，不做不可靠的自动猜测。

## 特性

- 自己构造 DNS A/AAAA 查询，直接问 `223.5.5.5` / `119.29.29.29`，支持 CNAME
- 支持 IPv4/IPv6 DNS 服务器；校验响应 TID/QR/question，响应截断时自动回退 TCP
- 标准库 `socket` 做 TCP connect 并计时，支持 IPv4 / IPv6
- `-L/--list-interfaces` 列出本机网卡，`-I/--interface` 绑定物理网卡
- `TCPING_INTERFACE` 环境变量固定网卡，换机器只改一次
- 检测到 DNS 解析结果为 `198.18.0.0/15` fake-ip 直接报错，不输出假结果
- 文本颜色、统计输出、JSON 输出
- 单文件、无第三方依赖；Windows/Linux/macOS 共用同一份代码
- Windows 绑定不需要管理员；Linux 需要 `CAP_NET_RAW`；macOS 权限不足时 `sudo`

## 安装

### Linux / macOS

```bash
curl -fSsL -o /tmp/tcping.py \
  https://raw.githubusercontent.com/rsdgnchen/tcping/main/tcping.py

sudo install -m 755 /tmp/tcping.py /usr/local/bin/tcping
tcping -v
```

需要 Python 3.10+（CI 覆盖 3.10/3.11/3.12/3.13）。GitHub 是唯一来源，内网也直接使用上面的地址；
生产环境建议固定 tag 或 commit，而不是长期从 `main` 安装。

> `tcping-direct` **不是本项目的安装目标**：它是 NixOS/网关包装给同一份直连 wrapper 的显式别名。
> 上游只安装 `tcping`；网关上的 `tcping` 本身已经绕过 tun。需要 `tcping-direct` 时由网关的
> NixOS 包装生成（见 [NixOS / 同步](#nixos--同步)）。非 NixOS 环境如果只想要这个名字，
> `ln -s tcping tcping-direct` 即可，不需要单独安装。

### Windows

在本机用 PyInstaller 打包（见下一节），或直接运行 `python tcping.py`。
把 `tcping.exe` 放到 `PATH` 里的目录（例如 `D:\Tools`），然后：

```powershell
tcping -v
```

### 从源码运行

```bash
python3 tcping.py -v
```

源码本身不需要编译；Windows 只是可选地把 [tcping.py](tcping.py) 打包成单个 exe。

## 编译 Windows exe

在 Windows 上安装 Python 3.12（或 3.10+），然后：

```powershell
py -3 --version
py -3 -m pip install --user pyinstaller

# 在本仓库根目录（tcping.py 所在目录）
py -3 -m PyInstaller --onefile --clean --name tcping tcping.py
```

产物：

```text
dist\tcping.exe
```

验证并替换：

```powershell
.\dist\tcping.exe -v
.\dist\tcping.exe -L
```

- `--onefile` 是单文件，启动会稍慢；想启动快可以用 `--onedir`，产物是整个
  `dist\tcping` 目录。
- PyInstaller 不能从 Linux/macOS 交叉编译 Windows exe，必须在 Windows 上打包。
- 某些杀毒软件会把无签名的 PyInstaller 单文件误报；公司环境可改用 `--onedir`，
  或对产物做签名/加白。

## 快速开始

```bash
tcping 1.1.1.1 443 -c 4
tcping github.com 443 -c 4
tcping -c 4 github.com 443
tcping -6 -c 4 2606:4700:4700::1111 443
tcping -j 1.1.1.1 53 -c 1
```

本机 TUN 场景：

```bash
tcping -L
tcping -I 20 github.com 443 -c 4          # Windows ifIndex
sudo tcping -I eth0 github.com 443 -c 4   # Linux 接口名
sudo tcping -I en0 github.com 443 -c 4    # macOS 接口名
```

## 参数

| 参数 | 作用 |
|---|---|
| `-c/--count N` | 探测次数，0 = 不限（默认 0，Ctrl+C 结束） |
| `-i/--interval SEC` | 探测间隔秒数（默认 1，必须 > 0） |
| `-t/--timeout SEC` | 单次超时秒数（默认 3，上限 86400） |
| `-4/--ipv4` | 只解析 IPv4 |
| `-6/--ipv6` | 只解析 IPv6 |
| `-j/--json` | JSON 输出 |
| `--dns A,B` | 自定义 DNS 服务器 IP（IPv4/IPv6），逗号分隔 |
| `-L/--list-interfaces` | 列出本机网卡（调用系统命令，不自动选择） |
| `-I/--interface VALUE` | 绑定网卡：Windows 用 ifIndex，Linux/macOS 用接口名 |
| `--no-interface` | 等价于 `--interface none`，本次不绑定 |
| `--color auto\|always\|never` | 颜色模式（默认 auto） |
| `--no-color` | 等价于 `--color never` |
| `-h/--help` | 帮助 |
| `-v/--version` | 版本 |

`-i` 是 interval（间隔），`-I` 是 interface（网卡），大小写不同。

颜色默认只在 TTY 下开启；管道、`-j`、`NO_COLOR=1`、`TERM=dumb` 自动关闭。
JSON 模式不受颜色影响。

## 本机 TUN：半自动指定网卡

TUN 是按路由接管所有进程的；`--dns` 只换 DNS 服务器，不换出口，所以不指定
网卡时探测会被 TUN 在本机接住，RTT 稳定在 `0.5ms` 左右。

### 1. 查网卡

```bash
tcping -L
```

`-L` 直接调用系统命令，只输出精简信息，不会 dump 整张路由表：

- **Windows**：`netsh interface ipv4 show interfaces`，输出
  `Idx / State / Name`，通常 1 秒内。需要 IP/网关时用
  `ipconfig` 或 `Get-NetIPConfiguration` 另查。
- **Linux**：`ip -br addr` + `ip route show default`。
- **macOS**：`ifconfig -l` + `route -n get default`。

Windows 先选 `State=connected` 的以太网/WLAN，需要确认 IP/网关时再用
`ipconfig` 或 `Get-NetIPConfiguration`；Linux/macOS 选有默认路由的物理网卡。
排除 `Mihomo`、`Wintun`、`WSL`、`VPN`、`tun`、`utun`、`wg` 等。

Windows 的 `-L` 大致长这样：

```text
Idx     Met         MTU          State                Name
---  ----------  ----------  ------------  ---------------------------
 20          25        1500  connected     以太网
 48           0        1500  connected     Mihomo
 39           0        1500  connected     vEthernet (WSL ...)
  5          35        1500  disconnected  WLAN
```

### 2. 指定网卡

```powershell
tcping -I 20 github.com 443 -c 4          # Windows：ifIndex
```

```bash
sudo tcping -I eth0 github.com 443 -c 4   # Linux：接口名
sudo tcping -I en0 github.com 443 -c 4    # macOS：接口名
```

- Windows 不需要管理员。
- Linux 的 `SO_BINDTODEVICE` 需要 root 或 `CAP_NET_RAW`。
- macOS 的 `IP_BOUND_IF` 权限不足时加 `sudo`。
- `-I` 只影响 tcping 自己，TUN 对其他程序不变。
- 回环目标 `127.0.0.1` / `::1` 自动跳过绑定。

### 3. 固定配置（推荐每台机器配一次）

```powershell
# Windows：写用户环境变量，重开终端生效
setx TCPING_INTERFACE 20
```

```bash
# Linux：写进 ~/.bashrc
export TCPING_INTERFACE=eth0

# macOS：写进 ~/.zshrc
export TCPING_INTERFACE=en0
```

优先级：

```text
-I/--interface  >  TCPING_INTERFACE  >  不绑定
```

不设置时 tcping 走系统路由，可能被 TUN 接住，表现为 `0.5ms`。

清空：

```powershell
# Windows：清用户环境变量；重开终端
[Environment]::SetEnvironmentVariable("TCPING_INTERFACE", $null, "User")
# 清当前 PowerShell 会话
Remove-Item Env:TCPING_INTERFACE -ErrorAction SilentlyContinue
```

```bash
# Linux / macOS
unset TCPING_INTERFACE
# 同时删除 profile 里的 export 行
```

### 4. 自己查（`-L` 不可用时）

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

### 为什么不做全自动

Windows 上 TUN、Hyper-V/WSL、VPN、Wi-Fi Direct 可能同时存在多个“有网关”
的适配器；Linux 上 `SO_BINDTODEVICE` 还受权限限制。自动选择只能是启发式，
选错时测到的是代理/回环，反而更危险。显式指定一次，行为可预测。

## 远端网关（推荐软路由 / 局域网）

如果客户端走代理网关，本地 DNS 可能被 fake-ip/透明代理影响；从网关的网络位置
测试最稳。网关上通常有 UID wrapper（例如 `tcping-direct`；它是网关包装的别名，不是单独安装的版本），不需要再指定网卡。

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

## 统计与 JSON

文本统计：

```text
--- github.com:443 TCPing statistics ---
2 probes transmitted on port 443 | 2 received, 0.0% packet loss
successful: 2 | unsuccessful: 0
last success: 2026-12-04 00:52:17 | last failure: never
rtt min/avg/max: 92.279/96.059/99.839 ms
duration: 1.1s (2026-12-04 00:52:16 -> 2026-12-04 00:52:17)
```

`-j` 输出单行 JSON，`summary` 包含：

```text
sent, received, loss_percent, successful, unsuccessful,
min_ms, avg_ms, max_ms, last_success, last_failure,
started_at, ended_at, duration_s
```

每个 probe 额外带 `at`（ISO 时间）。

退出码：

| 退出码 | 含义 |
|---|---|
| `0` | 至少一次成功 |
| `1` | 全部失败，或解析失败 / fake-ip |
| `2` | 参数、端口或网卡绑定错误 |
| `130` | 初始化阶段（如 DNS 解析）被 Ctrl+C 中断 |

## 常见问题

| 现象 | 原因 / 处理 |
|---|---|
| RTT 稳定在 `0.5ms` | TUN 本机接住了。`tcping -L` 查网卡，然后 `-I` 或 `TCPING_INTERFACE` |
| 解析到 `198.18.x` | fake-ip。绑定物理网卡，或换网关/真实 IP |
| 解析到不像目标的 IP | DNS 污染。用 `--dns`、真实 IP，或到网关测 |
| 连接全部超时 | 目标不可达，或所在网络不允许直连；超时就是真实结果 |
| Linux 绑定报 `Operation not permitted` | `SO_BINDTODEVICE` 需要 root/CAP_NET_RAW，加 `sudo` |
| macOS 绑定报权限错误 | `IP_BOUND_IF` 权限不足，加 `sudo` |
| Windows 开了「严格路由」后 DNS 直连失败 | WFP 拦了非 TUN 的 53 端口；关严格路由或改用真实 IP |
| `TCPING_INTERFACE` 不生效 | `setx`/`export` 需要重开终端；`-I` 优先级更高 |
| `-L` 没有输出 | 系统命令不可用；按 README 手动执行 `ip` / `ifconfig` / `Get-NetAdapter` |
| 颜色不显示 | 非 TTY/管道自动关闭；需要时加 `--color always` |
| SSH 远端 JSON 解析失败 | 不要用 `ssh -t`，PTY 会污染输出 |

其他限制：

- DNS 默认走普通 UDP，响应被截断时自动改用 TCP 重试；不提供 DoH/DoT，DNS 被污染时仍可能拿到错误 IP。
- `--dns` 只接受 IPv4/IPv6 字面量，不接受 `dns.google` 这类主机名（否则会退回系统 DNS）。
- hostname 只通过 `--dns` 的服务器解析，不读 `/etc/hosts`、mDNS，也不走系统 DNS。
- 一个域名有多个 A/AAAA 时只使用第一个地址，不会自动尝试其他 IP。
- `-t` 对每个 DNS 服务器、每次 TCP connect 分别生效；默认两个 DNS 服务器时首包前最多等 2×timeout。
- `-j` 会保留全部 probe；不限次数长时间运行时内存会持续增长，建议配合 `-c`。
- fake-ip 检测只覆盖 `198.18.0.0/15`；自定义 fake-ip 段不在保护范围内。字面量 `198.18.x.x` 不会被拦截（只检查 DNS 解析结果）。
- 绑定物理网卡只解决 TUN 接管，不解决 DNS 污染；两者要分别处理。
- 本机 TUN 的 bypass 只影响 tcping 的 socket，不改变系统的全局路由。

## 设计说明

- **单文件、标准库**：方便 `curl` 安装，也方便在网关/树莓派上直接跑。
- **自己发 DNS**：不信任系统 DNS 的 fake-ip/污染；DNS 和 TCP 使用同一个出口。
- **显式选网卡**：TUN/VPN/Hyper-V/WSL 组合下自动选择不可靠，所以把“选哪张网卡”
  做成一次配置，而不是每次猜。
- **Windows** 用 `IP_UNICAST_IF`/`IPV6_UNICAST_IF`；**Linux** 用
  `SO_BINDTODEVICE`；**macOS** 用 `IP_BOUND_IF`/`IPV6_BOUND_IF`。
- **网关上的 UID wrapper** 是系统层策略路由，和本机 socket 绑定是两条路径，
  但都能让 tcping 不在 TUN 里。

## NixOS / 同步

在代理网关的 NixOS 配置中，脚本会被包成 UID 990 的 `tcping`，并额外提供
`tcping-direct` 作为同一 wrapper 的显式别名；两者行为一致。`tcping-direct`
不是本仓库的独立可安装产物；上游只安装 `tcping`。这个独立仓库
同时给 PC / 树莓派等客户端 `curl` 安装用。

NixOS 部署侧按 commit 固定引用本仓库的 `tcping.py`（`fetchurl` + sha256），
升级时更新引用地址和 hash。改脚本时两边保持同步。

## Debian / 通用 Linux 网关

适用：Debian/Ubuntu 网关跑 mihomo/Clash tun，希望 `tcping` 绕过 tun/fake-ip。
做法与 NixOS 的 `nettest.nix` 相同：**专用系统用户 + UID 策略路由 + sudo wrapper**。

### 1. 安装脚本

```bash
sudo install -d -m 755 /usr/local/lib/tcping
sudo curl -fSsL -o /usr/local/lib/tcping/tcping.py \
  https://raw.githubusercontent.com/rsdgnchen/tcping/main/tcping.py
sudo chmod 755 /usr/local/lib/tcping/tcping.py
```

### 2. 专用用户

```bash
# 990 被占用就换一个，后面 ip rule 的 uidrange 同步改
getent passwd 990 >/dev/null || sudo useradd --system --uid 990 \
  --no-create-home --shell /usr/sbin/nologin nettest
```

### 3. 策略路由（systemd 持久化）

```bash
sudo tee /etc/systemd/system/tcping-iprule.service >/dev/null <<'EOF'
[Unit]
Description=tcping direct UID policy routing
After=network-online.target mihomo.service
Wants=network-online.target

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/bin/sh -c 'ip rule add uidrange 990-990 lookup main pref 100 2>/dev/null || true; ip -6 rule add uidrange 990-990 lookup main pref 100 2>/dev/null || true'
ExecStop=/bin/sh -c 'ip rule del uidrange 990-990 lookup main pref 100 2>/dev/null || true; ip -6 rule del uidrange 990-990 lookup main pref 100 2>/dev/null || true'

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable --now tcping-iprule.service
```

- `pref 100` 要排在 mihomo/Clash 的 tun 规则之前；先 `ip rule show` 看现有规则，必要时调小；
- `lookup main` 依赖主路由表里有真实默认路由；如果 `main` 没有默认路由，先修 Debian 网关的默认路由；
- 没有 tun 的普通 Debian 网关不需要这一节，直接装脚本即可。

### 4. wrapper + sudoers

```bash
sudo tee /usr/local/bin/tcping >/dev/null <<'EOF'
#!/bin/sh
exec sudo -u nettest /usr/bin/python3 /usr/local/lib/tcping/tcping.py "$@"
EOF
sudo chmod 755 /usr/local/bin/tcping
sudo ln -sf /usr/local/bin/tcping /usr/local/bin/tcping-direct

# 让登录用户能免密以 nettest 身份执行；yaha 换成你的用户
sudo tee /etc/sudoers.d/tcping >/dev/null <<'EOF'
Defaults:yaha !requiretty
yaha ALL=(nettest) NOPASSWD: /usr/bin/python3 /usr/local/lib/tcping/tcping.py *
EOF
sudo chmod 440 /etc/sudoers.d/tcping
sudo visudo -cf /etc/sudoers.d/tcping
```

- `tcping-direct` 只是同一个 wrapper 的别名，行为与 `tcping` 完全一致；
- 如果只给 root 用，可去掉 sudoers，wrapper 直接 `exec /usr/bin/python3 ...`。

### 5. 验证

```bash
ip rule show | grep 990
sudo -u nettest ip route get 1.1.1.1        # 应走 main 的真实默认路由，不是 tun
tcping -v
tcping 1.1.1.1 53 -c 4
tcping-direct 1.1.1.1 53 -c 4
```

预期：`tcping` 与 `tcping-direct` 输出一致；不再报 `198.18.x` fake-ip；
RTT 是网关到目标的真实延迟。

### 6. 仍然走代理时

如果 `sudo -u nettest ip route get 1.1.1.1` 仍显示 tun：

- `ip rule show` 里 UID 990 的规则被 mihomo/Clash 的规则抢先：把 `pref 100` 调小；
- mihomo/Clash 用 `iptables REDIRECT/TPROXY` 而非纯 tun：需要在防火墙里按
  `--uid-owner 990` 放行/跳过，否则 `ip rule` 也救不了；
- DNS 仍返回 fake-ip：检查 DNS 劫持是否也命中了 UID 990；必要时对 UID 990
  跳过 DNS 劫持。

## License

MIT，见 [LICENSE](LICENSE)。
