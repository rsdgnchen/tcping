#!/usr/bin/env python3
"""tcping — minimal TCP ping with direct DNS resolution.

Standalone single-file tool: no third-party packages, no compile step.
On the gateway host the Nix wrapper runs it as the `nettest` UID so traffic
bypasses mihomo tun/fake-ip; on a PC/Pi it can be installed directly and runs
as the current user.

On every platform the physical egress interface is auto-detected on a
best-effort basis and both the DNS UDP socket and the TCP probe socket are
bound to it, so tcping bypasses Clash/mihomo TUN without changing the system
route table or disabling TUN for other applications. Use --interface IFINDEX
to override the detected NIC, or --no-interface to disable binding.
"""

import ctypes
import ipaddress
import json
import os
import random
import socket
import struct
import subprocess
import sys
import time
from datetime import datetime

VERSION = "1.6.3"
DEFAULT_DNS = ["223.5.5.5", "119.29.29.29"]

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
        if index <= 0:
            raise ValueError("网卡索引必须大于 0")
        return index
    try:
        return socket.if_nametoindex(value)
    except (OSError, AttributeError) as exc:
        raise ValueError(
            "无法解析网卡 %r: %s（Windows 用 ifIndex，Linux/macOS 用接口名）"
            % (value, exc)
        )


VIRTUAL_IFACE_PREFIXES = (
    "lo", "tun", "tap", "wg", "utun", "clash", "mihomo", "meta",
    "docker", "br-", "veth", "virbr", "vmnet", "tailscale", "zt",
)

# macOS socket options.
MAC_IP_BOUND_IF = 25
MAC_IPV6_BOUND_IF = 125

WINDOWS_TUN_WORDS = (
    "wintun", "mihomo", "clash", "tun", "tap", "vpn",
    "wireguard", "openvpn", "meta", "sing-box",
)
WINDOWS_VIRTUAL_WORDS = WINDOWS_TUN_WORDS + ("hyper-v", "vmware", "virtualbox")


class _MIB_IPFORWARDROW(ctypes.Structure):
    _fields_ = [
        ("dwForwardDest", ctypes.c_uint32),
        ("dwForwardMask", ctypes.c_uint32),
        ("dwForwardPolicy", ctypes.c_uint32),
        ("dwForwardNextHop", ctypes.c_uint32),
        ("dwForwardIfIndex", ctypes.c_uint32),
        ("dwForwardType", ctypes.c_uint32),
        ("dwForwardProto", ctypes.c_uint32),
        ("dwForwardAge", ctypes.c_uint32),
        ("dwForwardNextHopAS", ctypes.c_uint32),
        ("dwForwardMetric1", ctypes.c_uint32),
        ("dwForwardMetric2", ctypes.c_uint32),
        ("dwForwardMetric3", ctypes.c_uint32),
        ("dwForwardMetric4", ctypes.c_uint32),
        ("dwForwardMetric5", ctypes.c_uint32),
    ]


class _MIB_IPFORWARDTABLE(ctypes.Structure):
    _fields_ = [
        ("dwNumEntries", ctypes.c_uint32),
        ("table", _MIB_IPFORWARDROW * 1),
    ]


class _MIB_IFROW(ctypes.Structure):
    _fields_ = [
        ("wszName", ctypes.c_wchar * 256),
        ("dwIndex", ctypes.c_uint32),
        ("dwType", ctypes.c_uint32),
        ("dwMtu", ctypes.c_uint32),
        ("dwSpeed", ctypes.c_uint32),
        ("dwPhysAddrLen", ctypes.c_uint32),
        ("bPhysAddr", ctypes.c_ubyte * 8),
        ("dwAdminStatus", ctypes.c_uint32),
        ("dwOperStatus", ctypes.c_uint32),
        ("dwLastChange", ctypes.c_uint32),
        ("dwInOctets", ctypes.c_uint32),
        ("dwInUcastPkts", ctypes.c_uint32),
        ("dwInNUcastPkts", ctypes.c_uint32),
        ("dwInDiscards", ctypes.c_uint32),
        ("dwInErrors", ctypes.c_uint32),
        ("dwInUnknownProtos", ctypes.c_uint32),
        ("dwOutOctets", ctypes.c_uint32),
        ("dwOutUcastPkts", ctypes.c_uint32),
        ("dwOutNUcastPkts", ctypes.c_uint32),
        ("dwOutDiscards", ctypes.c_uint32),
        ("dwOutErrors", ctypes.c_uint32),
        ("dwOutQLen", ctypes.c_uint32),
        ("dwDescrLen", ctypes.c_uint32),
        ("bDescr", ctypes.c_ubyte * 256),
    ]


class _IP_ADDR_STRING(ctypes.Structure):
    pass


_IP_ADDR_STRING._fields_ = [
    ("Next", ctypes.POINTER(_IP_ADDR_STRING)),
    ("IpAddress", ctypes.c_char * 16),
    ("IpMask", ctypes.c_char * 16),
    ("Context", ctypes.c_uint32),
]


class _IP_ADAPTER_INFO(ctypes.Structure):
    pass


_IP_ADAPTER_INFO._fields_ = [
    ("Next", ctypes.POINTER(_IP_ADAPTER_INFO)),
    ("ComboIndex", ctypes.c_uint32),
    ("AdapterName", ctypes.c_char * 260),
    ("Description", ctypes.c_char * 132),
    ("AddressLength", ctypes.c_uint),
    ("Address", ctypes.c_ubyte * 8),
    ("Index", ctypes.c_uint32),
    ("Type", ctypes.c_uint),
    ("DhcpEnabled", ctypes.c_uint),
    ("CurrentIpAddress", ctypes.POINTER(_IP_ADDR_STRING)),
    ("IpAddressList", _IP_ADDR_STRING),
    ("GatewayList", _IP_ADDR_STRING),
]


def _windows_if_ok(index, iphlpapi, allow_virtual=False):
    row = _MIB_IFROW()
    row.dwIndex = index
    if iphlpapi.GetIfEntry(ctypes.byref(row)) != 0:
        return False
    if row.dwOperStatus != 1 or row.dwType not in (6, 71):
        return False
    length = min(int(row.dwDescrLen), 256)
    desc = bytes(row.bDescr[:length]).decode("ascii", "ignore").lower()
    words = WINDOWS_TUN_WORDS if allow_virtual else WINDOWS_VIRTUAL_WORDS
    return not any(word in desc for word in words)


def _windows_is_physical(index, iphlpapi):
    return _windows_if_ok(index, iphlpapi)


def _windows_auto_interface_from_routes(iphlpapi):
    iphlpapi.GetIfEntry.argtypes = [ctypes.POINTER(_MIB_IFROW)]
    iphlpapi.GetIfEntry.restype = ctypes.c_uint32
    iphlpapi.GetIpForwardTable.argtypes = [
        ctypes.POINTER(_MIB_IPFORWARDTABLE),
        ctypes.POINTER(ctypes.c_uint32),
        ctypes.c_int,
    ]
    iphlpapi.GetIpForwardTable.restype = ctypes.c_uint32

    size = ctypes.c_uint32(0)
    if iphlpapi.GetIpForwardTable(None, ctypes.byref(size), 1) != 122:
        return None
    buf = ctypes.create_string_buffer(size.value)
    table = ctypes.cast(buf, ctypes.POINTER(_MIB_IPFORWARDTABLE))
    if iphlpapi.GetIpForwardTable(table, ctypes.byref(size), 1) != 0:
        return None

    rows = ctypes.cast(
        ctypes.addressof(table.contents) + ctypes.sizeof(ctypes.c_uint32),
        ctypes.POINTER(_MIB_IPFORWARDROW),
    )
    candidates = []
    for i in range(int(table.contents.dwNumEntries)):
        row = rows[i]
        if row.dwForwardDest == 0 and row.dwForwardMask == 0 and row.dwForwardIfIndex:
            candidates.append((int(row.dwForwardMetric1), int(row.dwForwardIfIndex)))
    for _metric, index in sorted(candidates):
        if _windows_is_physical(index, iphlpapi):
            return index
    return None


def _windows_auto_interface_fallback(iphlpapi):
    """路由表没有物理默认路由时，找有 IPv4 地址且有网关的物理适配器。"""
    iphlpapi.GetAdaptersInfo.argtypes = [
        ctypes.POINTER(_IP_ADAPTER_INFO),
        ctypes.POINTER(ctypes.c_uint32),
    ]
    iphlpapi.GetAdaptersInfo.restype = ctypes.c_uint32
    iphlpapi.GetIfEntry.argtypes = [ctypes.POINTER(_MIB_IFROW)]
    iphlpapi.GetIfEntry.restype = ctypes.c_uint32

    size = ctypes.c_uint32(0)
    if iphlpapi.GetAdaptersInfo(None, ctypes.byref(size)) != 111:
        return None
    buf = ctypes.create_string_buffer(size.value)
    adapter = ctypes.cast(buf, ctypes.POINTER(_IP_ADAPTER_INFO))
    if iphlpapi.GetAdaptersInfo(adapter, ctypes.byref(size)) != 0:
        return None

    relaxed = []
    while adapter:
        info = adapter.contents
        if info.Type in (6, 71) and info.Index:
            ip = bytes(info.IpAddressList.IpAddress).split(b"\0", 1)[0].decode("ascii", "ignore")
            gateway = bytes(info.GatewayList.IpAddress).split(b"\0", 1)[0].decode("ascii", "ignore")
            if (
                ip
                and ip != "0.0.0.0"
                and not ip.startswith(("198.18.", "198.19."))
                and gateway
                and gateway != "0.0.0.0"
            ):
                index = int(info.Index)
                if _windows_if_ok(index, iphlpapi):
                    return index
                if _windows_if_ok(index, iphlpapi, allow_virtual=True):
                    relaxed.append(index)
        adapter = info.Next
    return relaxed[0] if relaxed else None


def _windows_powershell_auto():
    """最后兜底：让 Windows 自己报告哪个接口有 IPv4 默认网关。"""
    script = (
        "Get-NetIPConfiguration -ErrorAction SilentlyContinue | "
        "Where-Object { $_.IPv4DefaultGateway -and "
        "$_.InterfaceAlias -notmatch 'Mihomo|Clash|TUN|wintun|WSL|Loopback|VPN|WireGuard|OpenVPN' } | "
        "Select-Object -First 1 -ExpandProperty InterfaceIndex"
    )
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    for exe in ("powershell.exe", "pwsh.exe"):
        try:
            proc = subprocess.run(
                [exe, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script],
                capture_output=True, text=True, errors="replace", timeout=5,
                creationflags=flags,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        for line in reversed(proc.stdout.splitlines()):
            line = line.strip()
            if line.isdigit() and int(line) > 0:
                return int(line)
    return None


def _windows_auto_interface_impl():
    try:
        iphlpapi = ctypes.windll.iphlpapi
    except AttributeError:
        return _windows_powershell_auto()
    try:
        index = _windows_auto_interface_from_routes(iphlpapi)
    except Exception:
        index = None
    if index is not None:
        return index
    try:
        index = _windows_auto_interface_fallback(iphlpapi)
    except Exception:
        index = None
    if index is not None:
        return index
    return _windows_powershell_auto()


def _windows_auto_interface():
    try:
        return _windows_auto_interface_impl()
    except Exception:
        # 平台探测是 best-effort，任何 ctypes/API 差异都不应影响主流程。
        return None


def _linux_auto_interface():
    """从 /proc/net/route 找默认路由的物理网卡；失败返回 None。"""
    try:
        with open("/proc/net/route", "r", encoding="ascii", errors="ignore") as handle:
            next(handle, None)
            candidates = []
            for line in handle:
                parts = line.split()
                if len(parts) < 8:
                    continue
                iface, dest, _gateway, flags, _ref, _use, metric, mask = parts[:8]
                if dest != "00000000" or mask != "00000000":
                    continue
                try:
                    if not (int(flags, 16) & 0x1):
                        continue
                    candidates.append((int(metric), iface))
                except ValueError:
                    continue
    except OSError:
        return None
    for _metric, iface in sorted(candidates):
        if iface.startswith(VIRTUAL_IFACE_PREFIXES):
            continue
        try:
            return socket.if_nametoindex(iface)
        except OSError:
            continue
    return None


def _macos_auto_interface():
    """从 netstat 默认路由里找物理网卡；失败返回 None。"""
    for exe in ("/usr/sbin/netstat", "netstat"):
        try:
            proc = subprocess.run(
                [exe, "-rn", "-f", "inet"],
                capture_output=True, text=True, errors="replace", timeout=5,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        for line in proc.stdout.splitlines():
            parts = line.split()
            if len(parts) < 4 or parts[0] != "default":
                continue
            iface = parts[3]
            if iface.startswith(VIRTUAL_IFACE_PREFIXES):
                continue
            try:
                return socket.if_nametoindex(iface)
            except OSError:
                continue
    return None


def auto_interface():
    if IS_WINDOWS:
        return _windows_auto_interface()
    if IS_LINUX:
        return _linux_auto_interface()
    if IS_MACOS:
        return _macos_auto_interface()
    return None


def resolve_interface(value):
    """None=自动（best-effort）；auto=自动（失败报错）；none/off=不绑定。"""
    if value is None:
        return auto_interface()
    if value in ("none", "off"):
        return None
    if value == "auto":
        index = auto_interface()
        if index is None:
            raise ValueError("无法自动选择物理网卡；请用 --interface IFINDEX 指定")
        return index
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
        # 需要 root 或 CAP_NET_RAW；普通用户失败后由 default auto 回退。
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
  -i, --interval SEC  探测间隔秒数（默认 1）
  -t, --timeout SEC   单次超时秒数（默认 3）
  -4, --ipv4          只解析 IPv4
  -6, --ipv6          只解析 IPv6
  -j, --json          JSON 输出
  --dns SERVERS       DNS 服务器，逗号分隔（默认 223.5.5.5,119.29.29.29）
  -I, --interface VALUE
                      绑定网卡：auto（默认）/ none / ifIndex
  --no-interface      等价于 --interface none
  --color MODE        颜色：auto（默认）/ always / never
  --no-color          等价于 --color never
  -h, --help          显示帮助
  -v, --version       显示版本

示例:
  tcping 1.1.1.1 443 -c 4
  tcping -c 4 github.com 443
  tcping -6 -c 4 2606:4700:4700::1111 443
  tcping --interface 12 github.com 443 -c 4
  tcping --no-interface 1.1.1.1 443 -c 4
"""
    )


def encode_name(name):
    out = b""
    for label in name.rstrip(".").split("."):
        raw = label.encode("idna")
        if not raw or len(raw) > 63:
            raise ValueError("invalid DNS label: %r" % label)
        out += bytes([len(raw)]) + raw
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
        if length == 0:
            off += 1
            if not jumped:
                next_off = off
            return ".".join(labels), next_off
        if off + 1 + length > len(data):
            raise ValueError("truncated DNS label")
        labels.append(data[off + 1:off + 1 + length].decode("idna"))
        off += 1 + length


def dns_query(name, qtype, server, timeout, ifindex=None):
    tid = random.randrange(0, 65536)
    packet = (
        struct.pack("!HHHHHH", tid, 0x0100, 1, 0, 0, 0)
        + encode_name(name)
        + struct.pack("!HH", qtype, 1)
    )
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        bind_interface(sock, ifindex)
        sock.settimeout(timeout)
        sock.sendto(packet, (server, 53))
        data, _ = sock.recvfrom(4096)
    finally:
        sock.close()

    if len(data) < 12:
        raise ValueError("short DNS response")
    rid, flags, qdcount, ancount, _, _ = struct.unpack("!HHHHHH", data[:12])
    if rid != tid or (flags & 0x000F):
        return [], []

    off = 12
    for _ in range(qdcount):
        _, off = read_name(data, off)
        off += 4

    ips = []
    cnames = []
    for _ in range(ancount):
        _, off = read_name(data, off)
        if off + 10 > len(data):
            raise ValueError("truncated DNS record")
        rtype, _, _, rdlen = struct.unpack("!HHIH", data[off:off + 10])
        rdata_start = off + 10
        off = rdata_start + rdlen
        if off > len(data):
            raise ValueError("truncated DNS rdata")
        if rtype == 1 and rdlen == 4:
            ips.append(socket.inet_ntop(socket.AF_INET, data[rdata_start:off]))
        elif rtype == 28 and rdlen == 16:
            ips.append(socket.inet_ntop(socket.AF_INET6, data[rdata_start:off]))
        elif rtype == 5:
            try:
                cname, _ = read_name(data, rdata_start)
                cnames.append(cname)
            except ValueError:
                pass
    return ips, cnames


def resolve(name, qtype, servers, timeout, depth=0, ifindex=None):
    for server in servers:
        try:
            ips, cnames = dns_query(name, qtype, server, timeout, ifindex=ifindex)
        except (OSError, ValueError):
            continue
        if ips:
            return ips
        if cnames and depth < 3:
            for cname in cnames:
                found = resolve(cname, qtype, servers, timeout, depth + 1, ifindex=ifindex)
                if found:
                    return found
    return []


def parse_args(argv):
    count = 0
    interval = 1.0
    timeout = 3.0
    family = 0
    json_out = False
    color_mode = "auto"
    servers = list(DEFAULT_DNS)
    interface = None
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
                count = int(value)
                if count < 0:
                    raise SystemExit("count 不能为负数")
            elif arg in ("-i", "--interval"):
                interval = float(value)
                if interval < 0:
                    raise SystemExit("interval 不能为负数")
            elif arg in ("-t", "--timeout"):
                timeout = float(value)
                if timeout <= 0:
                    raise SystemExit("timeout 必须大于 0")
            else:
                servers = [x.strip() for x in value.split(",") if x.strip()]
                if not servers:
                    raise SystemExit("--dns 不能为空")
            i += 2
        elif arg.startswith("-"):
            raise SystemExit("未知参数: " + arg)
        else:
            positional.append(arg)
            i += 1

    if len(positional) != 2:
        usage()
        raise SystemExit(2)
    return (
        positional[0], int(positional[1]), count, interval, timeout,
        family, json_out, color_mode, servers, interface,
    )


def literal_ip(host):
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return None
    return str(addr), (6 if addr.version == 6 else 4)


def probe(ip, port, timeout, ifindex=None):
    is6 = ":" in ip
    family = socket.AF_INET6 if is6 else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    try:
        bind_interface(sock, ifindex)
        sock.settimeout(timeout)
        start = time.perf_counter()
        if is6:
            sock.connect((ip, port, 0, 0))
        else:
            sock.connect((ip, port))
        return True, (time.perf_counter() - start) * 1000.0, None
    except OSError as exc:
        return False, None, str(exc)
    finally:
        sock.close()


def main(argv=None):
    _configure_stdio()
    argv = sys.argv[1:] if argv is None else argv
    try:
        (
            host, port, count, interval, timeout, family,
            json_out, color_mode, servers, interface,
        ) = parse_args(argv)
    except (ValueError, SystemExit) as exc:
        if isinstance(exc, SystemExit) and exc.code == 0:
            return 0
        if str(exc):
            print(exc, file=sys.stderr)
        return 2

    if not (1 <= port <= 65535):
        print("端口必须在 1-65535", file=sys.stderr)
        return 2

    try:
        ifindex = resolve_interface(interface)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2

    if ifindex is not None:
        try:
            validate_interface(ifindex)
        except OSError as exc:
            if interface is None:
                # 默认 auto 是 best-effort：没权限/不支持就按系统路由走。
                ifindex = None
            else:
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

    try:
        fake_net = ipaddress.ip_network("198.18.0.0/15")
    except ValueError:
        fake_net = None

    literal = literal_ip(host)
    if literal:
        ip, ip_family = literal
        if family and family != ip_family:
            print("目标 IP 与 -4/-6 冲突", file=sys.stderr)
            return 2
    else:
        qtypes = [1] if family == 4 else [28] if family == 6 else [1, 28]
        ip = ""
        for qtype in qtypes:
            ips = resolve(host, qtype, servers, timeout, ifindex=ifindex)
            if ips:
                ip = ips[0]
                break
        if not ip:
            print("无法解析 %s（或 DNS 被污染）" % host, file=sys.stderr)
            return 1

    if fake_net is not None and ipaddress.ip_address(ip) in fake_net:
        print("解析到 fake-ip %s；本机 DNS 被 mihomo 接管。" % ip, file=sys.stderr)
        print(
            "请改用真实 IP、用 --interface auto/IFINDEX 绑物理网卡，或在代理网关机器上运行 tcping。",
            file=sys.stderr,
        )
        return 1

    # 回环目标不需要（也不应该）绑物理网卡。
    if ifindex is not None and ipaddress.ip_address(ip).is_loopback:
        ifindex = None

    results = []
    started_at = now_local()
    ended_at = started_at
    last_success = None
    last_failure = None

    if not json_out:
        print(paint("TCPinging %s (%s) on port %s" % (host, ip, port), C_WHITE))

    try:
        while count == 0 or len(results) < count:
            ok, rtt, err = probe(ip, port, timeout, ifindex=ifindex)
            ended_at = now_local()
            results.append({"ok": ok, "rtt_ms": rtt, "error": err, "at": iso_ts(ended_at)})
            if ok:
                last_success = ended_at
            else:
                last_failure = ended_at
            if not json_out:
                if ok:
                    print(paint(
                        "Reply from %s (%s) on port %s time=%.3f ms" % (ip, ip, port, rtt),
                        rtt_color(rtt),
                    ))
                else:
                    print(paint(
                        "No reply from %s (%s) on port %s (%s)" % (ip, ip, port, err),
                        C_RED,
                    ))
            if count and len(results) >= count:
                break
            time.sleep(interval)
    except KeyboardInterrupt:
        if not json_out:
            print()

    sent = len(results)
    received = sum(1 for r in results if r["ok"])
    rtts = [r["rtt_ms"] for r in results if r["rtt_ms"] is not None]
    duration_s = max(0.0, (ended_at - started_at).total_seconds())
    summary = {
        "sent": sent,
        "received": received,
        "loss_percent": round((sent - received) * 100.0 / sent, 2) if sent else 0.0,
        "successful": received,
        "unsuccessful": sent - received,
        "min_ms": round(min(rtts), 3) if rtts else None,
        "avg_ms": round(sum(rtts) / len(rtts), 3) if rtts else None,
        "max_ms": round(max(rtts), 3) if rtts else None,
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
        if rtts:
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


if __name__ == "__main__":
    sys.exit(main())
