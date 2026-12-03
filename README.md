# tcping

单文件 Python TCP 端口探测工具，无第三方依赖、无编译。

- 自己构造 DNS A/AAAA 查询，直接问 `223.5.5.5` / `119.29.29.29`
- 用标准库 `socket` 做 TCP connect 并计时
- 延迟配色：`<100ms` 绿，`100-399ms` 黄，`>=400ms` 红
- `rtt min/avg/max` 三个值分别按各自延迟着色，标签保持黄色
- 检测到 `198.18.x`（mihomo fake-ip）会直接报错，不输出假结果

## 安装

```bash
curl -fSsL -o /tmp/tcping.py \
  http://192.168.31.9:3000/yaha/tcping/raw/branch/main/tcping.py

sudo install -m 755 /tmp/tcping.py /usr/local/bin/tcping
tcping -v
```

需要 Python 3。

## 用法

```bash
tcping 1.1.1.1 443 -c 4
tcping github.com 443 -c 4
tcping -c 4 github.com 443
tcping -6 -c 4 2606:4700:4700::1111 443
tcping -j 1.1.1.1 53 -c 1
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
| `--color auto|always|never` | 颜色模式（默认 auto） |
| `--no-color` | 关闭颜色 |
| `-h/--help` | 帮助 |
| `-v/--version` | 版本 |

颜色默认只在 TTY 下开启；管道、`-j`、`NO_COLOR=1`、`TERM=dumb` 自动关闭。

## 说明

- `tcping` 只解决 DNS/fake-ip 下的“真实 IP 解析 + TCP 探测”；
  如果所在网络把普通 UDP DNS 劫持成 fake-ip，脚本会提示 `fake-ip`，请换用可信 DNS/真实 IP，或在网关机器上运行。
- 在 `jump-sz` 上，NixOS 配置 `nixos-jump-sz` 会把该脚本包成 UID 990 的 `tcping`；
  这个独立仓库主要给 PC / 树莓派等客户端 curl 安装用。
- 本仓库与 `nixos-jump-sz/scripts/tcping.py` 保持同步；改脚本时两边都要更新。
