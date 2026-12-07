#!/usr/bin/env python3
"""tcping — minimal TCP ping with direct DNS resolution.

Standalone single-file tool: no third-party packages, no compile step.
On the gateway host the Nix wrapper runs it as the `nettest` UID so traffic
bypasses mihomo tun/fake-ip; on a PC/Pi it can be installed directly and runs
as the current user.

Local TUN bypass is semi-automatic: run -L to list interfaces, then use
-I/--interface (or the TCPING_INTERFACE environment variable) to bind the DNS
and TCP sockets to the physical NIC. There is no automatic NIC detection.
"""

import ipaddress
import json
import math
import os
import random
import socket
import struct
import subprocess
import sys
import time
from datetime import datetime

VERSION = "1.8.0"
DEFAULT_DNS = ["223.5.5.5", "119.29.29.29"]
MAX_SECONDS = 86400.0
MAX_INTERFACE_INDEX = 0xFFFFFFFF
MAX_CNAME_DEPTH = 8

# parse_args() 返回它表示“只列出网卡”，main() 据此提前返回。
LIST_INTERFACES = object()

IS_WINDOWS = sys.platform == "win32"
IS_LINUX = sys.platform.startswith("linux")
IS_MACOS = sys.platform == "darwin"
# Windows socket option numbers; the value is the interface index in network byte order.
WIN_IP_UNICAST_IF = 31
WIN_IPV6_UNICAST_IF = 31
SO_BINDTODEVICE = getattr(socket, "SO_BINDTODEVICE", 25)

USE_COLOR = False
C_RESET = "\033[0m"
C_RED = "\033[31m"
C_GREEN = "\033[32m"
C_YELLOW = "\033[33m"
C_WHITE = "\033[37m"


def paint(text, code):
    if not USE_COLOR or not code:
        return text
    return code + text + C_RESET


def rtt_color(rtt):
    """延迟配色：<100ms 绿，100-399ms 黄，>=400ms 红。"""
    if rtt < 100:
        return C_GREEN
    if rtt < 400:
        return C_YELLOW
    return C_RED


def now_local():
    return datetime.now().astimezone()


def fmt_ts(dt):
    return dt.strftime("%Y-%m-%d %H:%M:%S") if dt else "never"


def iso_ts(dt):
    return dt.isoformat(timespec="seconds") if dt else None


def split_scope(value):
    """把 fe80::1%eth0 拆成 (地址, zone)；普通地址 zone 为 None。"""
    if "%" in value:
        addr, _, zone = value.partition("%")
        return addr, zone
    return value, None


def ip_obj(value):
    """解析 IP，忽略 IPv6 zone；调用方保证是合法地址。"""
    addr, _ = split_scope(value)
    return ipaddress.ip_address(addr)


def sockaddr(host, port):
    """构造 socket 地址；IPv6 zone 名转成 ifIndex，供 connect/sendto 使用。"""
    addr, zone = split_scope(host)
    if ":" in addr:
        scope = 0
        if zone:
            scope = int(zone) if zone.isdigit() else socket.if_nametoindex(zone)
        return (addr, port, 0, scope)
    return (addr, port)


def _configure_stdio():
    """Windows 非 UTF-8 控制台/管道下避免中文输出抛 UnicodeEncodeError。"""
    for stream in (sys.stdout, sys.stderr):
        if stream is None:
            continue
        try:
            if stream.isatty():
                stream.reconfigure(errors="replace")
            else:
                stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, OSError, ValueError):
            pass


def interface_index(value):
    """把 --interface 的索引/名字转成 ifIndex。"""
    if value is None:
        return None
    if value.isdigit():
        index = int(value)
        if index <= 0 or index > MAX_INTERFACE_INDEX:
            raise ValueError("网卡索引必须在 1-%d 之间" % MAX_INTERFACE_INDEX)
        return index
    try:
        return socket.if_nametoindex(value)
    except (OSError, AttributeError) as exc:
        hint = "Windows 用 ifIndex" if IS_WINDOWS else "用接口名"
        raise ValueError("无法解析网卡 %r: %s（用 -L 查看；%s）" % (value, exc, hint))


MAC_IP_BOUND_IF = 25
MAC_IPV6_BOUND_IF = 125


def _run_command(command):
    """直接运行系统命令；返回码 0 才算成功。"""
    try:
        result = subprocess.run(command, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def list_interfaces():
    """调用系统自带命令列出网卡；不做自动选择。"""
    if IS_WINDOWS:
        print("# 选择 State/状态 为 connected/已连接 的以太网/WLAN；排除 Mihomo/Wintun/WSL/VPN。")
        print("# 指定: tcping -I <Idx> <host> <port>")
        print(flush=True)
        if not _run_command(["netsh", "interface", "ipv4", "show", "interfaces"]):
            print("# netsh 不可用；请手动运行：")
            print("Get-NetAdapter | Select-Object Name, ifIndex, Status")
        print()
        print("# 固定: setx TCPING_INTERFACE <Idx>")
        print('# 清空: [Environment]::SetEnvironmentVariable("TCPING_INTERFACE", $null, "User")')
    elif IS_LINUX:
        print("# 选择有局域网 IP + 默认网关的物理网卡；排除 tun/wg/docker/veth。")
        print("# 指定: sudo tcping -I <ifname> <host> <port>（需要 CAP_NET_RAW）")
        print(flush=True)
        if not _run_command(["ip", "-br", "addr"]):
            print("# ip 不可用；请手动运行：ifconfig -a")
        _run_command(["ip", "route", "show", "default"])
        print()
        print("# 固定: export TCPING_INTERFACE=<ifname>")
        print("# 清空: unset TCPING_INTERFACE")
    elif IS_MACOS:
        print("# 选择有局域网 IP + 默认网关的物理网卡；排除 utun/tun。")
        print("# 指定: sudo tcping -I <ifname> <host> <port>（权限不足时）")
        print(flush=True)
        _run_command(["ifconfig", "-l"])
        _run_command(["route", "-n", "get", "default"])
        print()
        print("# 固定: export TCPING_INTERFACE=<ifname>")
        print("# 清空: unset TCPING_INTERFACE")
    else:
        print("当前平台不支持 -L，请用系统命令查看网卡。")
    return 0


def resolve_interface(value):
    if value is None:
        return None
    if value in ("none", "off"):
        return None
    if value == "auto":
        raise ValueError("auto 已移除；请用 -L 查看网卡，再用 -I 指定")
    return interface_index(value)


def validate_interface(index):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        bind_interface(sock, index)
    finally:
        sock.close()


def bind_interface(sock, index):
    """让 socket 从指定网卡发出，绕过 TUN 的默认路由。"""
    if index is None:
        return
    if IS_WINDOWS:
        # 网络字节序（大端）；IPv4/IPv6 都是接口索引。
        value = struct.pack("!I", index)
        if sock.family == socket.AF_INET6:
            sock.setsockopt(socket.IPPROTO_IPV6, WIN_IPV6_UNICAST_IF, value)
        else:
            sock.setsockopt(socket.IPPROTO_IP, WIN_IP_UNICAST_IF, value)
        return
    if IS_LINUX:
        # 需要 root 或 CAP_NET_RAW。
        name = socket.if_indextoname(index)
        sock.setsockopt(socket.SOL_SOCKET, SO_BINDTODEVICE, name.encode())
        return
    if IS_MACOS:
        value = struct.pack("I", index)
        if sock.family == socket.AF_INET6:
            sock.setsockopt(socket.IPPROTO_IPV6, MAC_IPV6_BOUND_IF, value)
        else:
            sock.setsockopt(socket.IPPROTO_IP, MAC_IP_BOUND_IF, value)
        return
    raise OSError("当前平台不支持 --interface")


def usage():
    print(
        """用法: tcping <host/ip> <port> [选项]

选项:
  -c, --count N       探测次数，0 = 不限（默认 0，Ctrl+C 结束）
  -i, --interval SEC  探测间隔秒数（默认 1，必须 > 0）
  -t, --timeout SEC   单次超时秒数（默认 3，上限 86400）
  -4, --ipv4          只解析 IPv4
  -6, --ipv6          只解析 IPv6
  -j, --json          JSON 输出
  --dns SERVERS       DNS 服务器 IP，逗号分隔（默认 223.5.5.5,119.29.29.29）
  -L, --list-interfaces
                      列出本机网卡（调用系统命令）
  -I, --interface VALUE
                      绑定网卡（用 -L 查看；默认不绑定）
  --no-interface      等价于 --interface none
  --color MODE        颜色：auto（默认）/ always / never
  --no-color          等价于 --color never
  -h, --help          显示帮助
  -v, --version       显示版本

示例:
  tcping 1.1.1.1 443 -c 4
  tcping -c 4 github.com 443
  tcping -6 -c 4 2606:4700:4700::1111 443
  tcping -L
  tcping -I 20 github.com 443 -c 4
"""
    )


def encode_name(name):
    out = b""
    for label in name.rstrip(".").split("."):
        raw = label.encode("idna")
        if not raw or len(raw) > 63:
            raise ValueError("invalid DNS label: %r" % label)
        out += bytes([len(raw)]) + raw
    if len(out) + 1 > 255:
        raise ValueError("DNS name too long: %r" % name)
    return out + b"\x00"


def read_name(data, off):
    labels = []
    jumped = False
    next_off = off
    seen = set()
    while True:
        if off >= len(data):
            raise ValueError("truncated DNS name")
        length = data[off]
        if length & 0xC0 == 0xC0:
            if off + 1 >= len(data):
                raise ValueError("truncated DNS pointer")
            ptr = ((length & 0x3F) << 8) | data[off + 1]
            if not jumped:
                next_off = off + 2
                jumped = True
            if ptr in seen:
                raise ValueError("DNS pointer loop")
            seen.add(ptr)
            off = ptr
            continue
        if length & 0xC0:
            raise ValueError("unsupported DNS label type")
        if length == 0:
            off += 1
            if not jumped:
                next_off = off
            return ".".join(labels), next_off
        if off + 1 + length > len(data):
            raise ValueError("truncated DNS label")
        labels.append(data[off + 1:off + 1 + length].decode("idna"))
        off += 1 + length


def normalize_name(name):
    """统一成 IDNA Unicode 小写，便于比较响应里的 question。"""
    try:
        return name.rstrip(".").encode("idna").decode("idna").lower()
    except (UnicodeError, ValueError):
        return name.rstrip(".").lower()


def parse_dns_response(data, tid, name, qtype):
    """解析 DNS 响应；TID/QR/rcode/question 不匹配时返回空结果。"""
    if len(data) < 12:
        raise ValueError("short DNS response")
    rid, flags, qdcount, ancount, _, _ = struct.unpack("!HHHHHH", data[:12])
    if rid != tid or not (flags & 0x8000) or (flags & 0x000F):
        return [], []
    if qdcount != 1:
        return [], []

    off = 12
    qname, off = read_name(data, off)
    if off + 4 > len(data):
        raise ValueError("truncated DNS question")
    rqtype, rqclass = struct.unpack("!HH", data[off:off + 4])
    off += 4
    if (
        rqclass != 1
        or rqtype != qtype
        or normalize_name(qname) != normalize_name(name)
    ):
        return [], []

    ips = []
    cnames = []
    for _ in range(ancount):
        _, off = read_name(data, off)
        if off + 10 > len(data):
            raise ValueError("truncated DNS record")
        rtype, rclass, _, rdlen = struct.unpack("!HHIH", data[off:off + 10])
        rdata_start = off + 10
        off = rdata_start + rdlen
        if off > len(data):
            raise ValueError("truncated DNS rdata")
        if rclass != 1:
            continue
        if rtype == 1 and qtype == 1 and rdlen == 4:
            ips.append(socket.inet_ntop(socket.AF_INET, data[rdata_start:off]))
        elif rtype == 28 and qtype == 28 and rdlen == 16:
            ips.append(socket.inet_ntop(socket.AF_INET6, data[rdata_start:off]))
        elif rtype == 5:
            try:
                cname, _ = read_name(data, rdata_start)
                cnames.append(cname)
            except ValueError:
                pass
    return ips, cnames


def _recv_exact(sock, size):
    chunks = []
    while size:
        chunk = sock.recv(size)
        if not chunk:
            raise ValueError("short DNS response")
        chunks.append(chunk)
        size -= len(chunk)
    return b"".join(chunks)


def _dns_family(server):
    addr, _ = split_scope(server)
    return socket.AF_INET6 if ":" in addr else socket.AF_INET


def _dns_exchange_udp(packet, server, timeout, ifindex):
    sock = socket.socket(_dns_family(server), socket.SOCK_DGRAM)
    try:
        bind_interface(sock, ifindex)
        sock.settimeout(timeout)
        sock.connect(sockaddr(server, 53))
        sock.send(packet)
        return sock.recv(4096)
    finally:
        sock.close()


def _dns_exchange_tcp(packet, server, timeout, ifindex):
    sock = socket.socket(_dns_family(server), socket.SOCK_STREAM)
    try:
        bind_interface(sock, ifindex)
        sock.settimeout(timeout)
        sock.connect(sockaddr(server, 53))
        sock.sendall(struct.pack("!H", len(packet)) + packet)
        (length,) = struct.unpack("!H", _recv_exact(sock, 2))
        if length < 12:
            raise ValueError("short DNS response")
        return _recv_exact(sock, length)
    finally:
        sock.close()


def dns_query(name, qtype, server, timeout, ifindex=None):
    tid = random.randrange(0, 65536)
    packet = (
        struct.pack("!HHHHHH", tid, 0x0100, 1, 0, 0, 0)
        + encode_name(name)
        + struct.pack("!HH", qtype, 1)
    )
    data = _dns_exchange_udp(packet, server, timeout, ifindex)
    if len(data) < 12:
        raise ValueError("short DNS response")
    flags = struct.unpack("!H", data[2:4])[0]
    if flags & 0x0200:
        data = _dns_exchange_tcp(packet, server, timeout, ifindex)
    return parse_dns_response(data, tid, name, qtype)


def resolve(name, qtype, servers, timeout, depth=0, ifindex=None):
    for server in servers:
        try:
            ips, cnames = dns_query(name, qtype, server, timeout, ifindex=ifindex)
        except (OSError, ValueError):
            continue
        if ips:
            return ips
        if cnames and depth < MAX_CNAME_DEPTH:
            for cname in cnames:
                found = resolve(cname, qtype, servers, timeout, depth + 1, ifindex=ifindex)
                if found:
                    return found
    return []


def _validate_dns_servers(servers):
    for server in servers:
        addr, zone = split_scope(server)
        try:
            parsed = ipaddress.ip_address(addr)
        except ValueError:
            raise SystemExit("--dns 必须是 IPv4/IPv6 字面量: %r" % server)
        if zone and parsed.version != 6:
            raise SystemExit("--dns 的 IPv4 地址不能带接口名: %r" % server)
    return servers


def _number(value, label, cast):
    try:
        return cast(value)
    except (TypeError, ValueError):
        raise SystemExit("%s 必须是数字" % label)


def parse_args(argv):
    count = 0
    interval = 1.0
    timeout = 3.0
    family = 0
    json_out = False
    color_mode = "auto"
    servers = list(DEFAULT_DNS)
    interface = None
    list_flag = False
    positional = []

    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg in ("-h", "--help"):
            usage()
            raise SystemExit(0)
        if arg in ("-v", "--version"):
            print("tcping", VERSION)
            raise SystemExit(0)
        if arg in ("-4", "--ipv4"):
            family = 4
            i += 1
        elif arg in ("-6", "--ipv6"):
            family = 6
            i += 1
        elif arg in ("-j", "--json"):
            json_out = True
            i += 1
        elif arg in ("-L", "--list-interfaces"):
            list_flag = True
            i += 1
        elif arg == "--no-color":
            color_mode = "never"
            i += 1
        elif arg in ("-I", "--interface"):
            if i + 1 >= len(argv):
                raise SystemExit("缺少参数: " + arg)
            interface = argv[i + 1]
            i += 2
        elif arg == "--no-interface":
            interface = "none"
            i += 1
        elif arg == "--color":
            if i + 1 >= len(argv):
                raise SystemExit("缺少参数: --color")
            color_mode = argv[i + 1]
            if color_mode not in ("auto", "always", "never"):
                raise SystemExit("--color 必须是 auto/always/never")
            i += 2
        elif arg in ("-c", "--count", "-i", "--interval", "-t", "--timeout", "--dns"):
            if i + 1 >= len(argv):
                raise SystemExit("缺少参数: " + arg)
            value = argv[i + 1]
            if arg in ("-c", "--count"):
                count = _number(value, "count", int)
                if count < 0:
                    raise SystemExit("count 不能为负数")
            elif arg in ("-i", "--interval"):
                interval = _number(value, "interval", float)
                if not math.isfinite(interval) or interval <= 0:
                    raise SystemExit("interval 必须是大于 0 的有限数字")
                if interval > MAX_SECONDS:
                    raise SystemExit("interval 不能超过 %g 秒" % MAX_SECONDS)
            elif arg in ("-t", "--timeout"):
                timeout = _number(value, "timeout", float)
                if not math.isfinite(timeout) or timeout <= 0:
                    raise SystemExit("timeout 必须是大于 0 的有限数字")
                if timeout > MAX_SECONDS:
                    raise SystemExit("timeout 不能超过 %g 秒" % MAX_SECONDS)
            else:
                servers = [x.strip() for x in value.split(",") if x.strip()]
                if not servers:
                    raise SystemExit("--dns 不能为空")
                _validate_dns_servers(servers)
            i += 2
        elif arg.startswith("-"):
            raise SystemExit("未知参数: " + arg)
        else:
            positional.append(arg)
            i += 1

    if list_flag:
        return LIST_INTERFACES

    if len(positional) != 2:
        usage()
        raise SystemExit(2)
    return (
        positional[0], _number(positional[1], "端口", int), count, interval, timeout,
        family, json_out, color_mode, servers, interface,
    )


def literal_ip(host):
    addr, zone = split_scope(host)
    try:
        parsed = ipaddress.ip_address(addr)
    except ValueError:
        return None
    if zone and parsed.version != 6:
        return None
    text = str(parsed)
    if zone:
        text += "%" + zone
    return text, (6 if parsed.version == 6 else 4)


def probe(ip, port, timeout, ifindex=None):
    addr, _ = split_scope(ip)
    is6 = ":" in addr
    family = socket.AF_INET6 if is6 else socket.AF_INET
    sock = None
    try:
        sock = socket.socket(family, socket.SOCK_STREAM)
        bind_interface(sock, ifindex)
        sock.settimeout(timeout)
        start = time.perf_counter()
        sock.connect(sockaddr(ip, port))
        return True, (time.perf_counter() - start) * 1000.0, None
    except (OSError, ValueError, OverflowError) as exc:
        return False, None, str(exc)
    finally:
        if sock is not None:
            sock.close()


def _main(argv=None):
    _configure_stdio()
    argv = sys.argv[1:] if argv is None else argv
    try:
        parsed = parse_args(argv)
    except SystemExit as exc:
        code = exc.code
        if code == 0:
            return 0
        if isinstance(code, str):
            if code:
                print(code, file=sys.stderr)
            return 2
        return code if isinstance(code, int) else 2
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2

    if parsed is LIST_INTERFACES:
        return list_interfaces()

    (
        host, port, count, interval, timeout, family,
        json_out, color_mode, servers, interface,
    ) = parsed

    if not (1 <= port <= 65535):
        print("端口必须在 1-65535", file=sys.stderr)
        return 2

    if interface is None:
        interface = os.environ.get("TCPING_INTERFACE") or None

    try:
        ifindex = resolve_interface(interface)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2

    literal = literal_ip(host)
    ip = ""
    if literal:
        ip, ip_family = literal
        if family and family != ip_family:
            print("目标 IP 与 -4/-6 冲突", file=sys.stderr)
            return 2
        # 字面回环地址不需要（也不应该）绑定物理网卡，先于校验跳过。
        if ifindex is not None and ip_obj(ip).is_loopback:
            ifindex = None

    if ifindex is not None:
        try:
            validate_interface(ifindex)
        except (OSError, ValueError, OverflowError, struct.error) as exc:
            print("无法绑定网卡 %d: %s" % (ifindex, exc), file=sys.stderr)
            return 2

    global USE_COLOR
    if json_out or color_mode == "never":
        USE_COLOR = False
    elif color_mode == "always":
        USE_COLOR = True
    else:
        USE_COLOR = (
            sys.stdout.isatty()
            and os.environ.get("TERM", "") != "dumb"
            and "NO_COLOR" not in os.environ
        )

    fake_net = ipaddress.ip_network("198.18.0.0/15")

    if not literal:
        qtypes = [1] if family == 4 else [28] if family == 6 else [1, 28]
        for qtype in qtypes:
            ips = resolve(host, qtype, servers, timeout, ifindex=ifindex)
            if ips:
                ip = ips[0]
                break
        if not ip:
            print("无法解析 %s（或 DNS 被污染）" % host, file=sys.stderr)
            return 1

    if not literal and ip_obj(ip) in fake_net:
        print("解析到 fake-ip %s；本机 DNS 被 mihomo 接管。" % ip, file=sys.stderr)
        print(
            "请改用真实 IP、用 -I/TCPING_INTERFACE 指定物理网卡，或在代理网关机器上运行 tcping。",
            file=sys.stderr,
        )
        return 1

    # 域名解析到回环时同样不需要绑定网卡。
    if ifindex is not None and ip_obj(ip).is_loopback:
        ifindex = None

    results = [] if json_out else None
    sent = 0
    received = 0
    rtt_min = None
    rtt_max = None
    rtt_sum = 0.0
    started_at = now_local()
    ended_at = started_at
    last_success = None
    last_failure = None

    if not json_out:
        print(paint("TCPinging %s (%s) on port %s" % (host, ip, port), C_WHITE), flush=True)

    try:
        while count == 0 or sent < count:
            ok, rtt, err = probe(ip, port, timeout, ifindex=ifindex)
            ended_at = now_local()
            sent += 1
            if ok:
                received += 1
                rtt_min = rtt if rtt_min is None else min(rtt_min, rtt)
                rtt_max = rtt if rtt_max is None else max(rtt_max, rtt)
                rtt_sum += rtt
                last_success = ended_at
            else:
                last_failure = ended_at
            if json_out:
                results.append({"ok": ok, "rtt_ms": rtt, "error": err, "at": iso_ts(ended_at)})
            else:
                if ok:
                    print(paint(
                        "Reply from %s (%s) on port %s time=%.3f ms" % (host, ip, port, rtt),
                        rtt_color(rtt),
                    ), flush=True)
                else:
                    print(paint(
                        "No reply from %s (%s) on port %s (%s)" % (host, ip, port, err),
                        C_RED,
                    ), flush=True)
            if count and sent >= count:
                break
            time.sleep(interval)
    except KeyboardInterrupt:
        if not json_out:
            print()

    duration_s = max(0.0, (ended_at - started_at).total_seconds())
    summary = {
        "sent": sent,
        "received": received,
        "loss_percent": round((sent - received) * 100.0 / sent, 2) if sent else 0.0,
        "successful": received,
        "unsuccessful": sent - received,
        "min_ms": round(rtt_min, 3) if rtt_min is not None else None,
        "avg_ms": round(rtt_sum / received, 3) if received else None,
        "max_ms": round(rtt_max, 3) if rtt_max is not None else None,
        "last_success": iso_ts(last_success),
        "last_failure": iso_ts(last_failure),
        "started_at": iso_ts(started_at),
        "ended_at": iso_ts(ended_at),
        "duration_s": round(duration_s, 3),
    }

    if json_out:
        print(json.dumps({
            "host": host,
            "ip": ip,
            "port": port,
            "probes": results,
            "summary": summary,
        }, ensure_ascii=False))
    else:
        print()
        print(paint("--- %s:%s TCPing statistics ---" % (host, port), C_WHITE))
        print(paint(
            "%s probes transmitted on port %s | %s received, %s%% packet loss"
            % (sent, port, received, summary["loss_percent"]),
            C_WHITE,
        ))
        print(
            paint("successful: ", C_WHITE)
            + paint(str(received), C_GREEN)
            + paint(" | unsuccessful: ", C_WHITE)
            + paint(str(sent - received), C_RED)
        )
        print(
            paint("last success: ", C_WHITE)
            + paint(fmt_ts(last_success), C_WHITE)
            + paint(" | last failure: ", C_WHITE)
            + paint(fmt_ts(last_failure), C_WHITE)
        )
        if received:
            values = [
                paint("%.3f" % summary["min_ms"], rtt_color(summary["min_ms"])),
                paint("%.3f" % summary["avg_ms"], rtt_color(summary["avg_ms"])),
                paint("%.3f" % summary["max_ms"], rtt_color(summary["max_ms"])),
            ]
            print(
                paint("rtt min/avg/max: ", C_WHITE)
                + paint("/", C_WHITE).join(values)
                + paint(" ms", C_WHITE)
            )
        print(paint(
            "duration: %.1fs (%s -> %s)"
            % (duration_s, fmt_ts(started_at), fmt_ts(ended_at)),
            C_WHITE,
        ))
    return 0 if received else 1


def main(argv=None):
    try:
        return _main(argv)
    except KeyboardInterrupt:
        print(file=sys.stderr)
        return 130


if __name__ == "__main__":
    try:
        code = main()
        if sys.stdout is not None:
            sys.stdout.flush()
    except BrokenPipeError:
        # 管道下游提前退出（如 `tcping -L | head`）：静默丢弃剩余输出。
        try:
            devnull = os.open(os.devnull, os.O_WRONLY)
            os.dup2(devnull, sys.stdout.fileno())
            os.close(devnull)
        except (OSError, ValueError, AttributeError):
            pass
        code = 1
    sys.exit(code)
