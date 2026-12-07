import io
import json
import socket
import struct
import subprocess
import sys
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import tcping  # noqa: E402


def wire_name(name):
    out = b""
    for label in name.split("."):
        raw = label.encode("idna")
        out += bytes([len(raw)]) + raw
    return out + b"\x00"


def response(tid, qname, qtype, answers=b"", ancount=0, flags=0x8180, qdcount=1):
    return (
        struct.pack("!HHHHHH", tid, flags, qdcount, ancount, 0, 0)
        + wire_name(qname)
        + struct.pack("!HH", qtype, 1)
        + answers
    )


def a_answer(ip):
    return b"\xc0\x0c" + struct.pack("!HHIH", 1, 1, 60, 4) + socket.inet_aton(ip)


def aaaa_answer(ip):
    return b"\xc0\x0c" + struct.pack("!HHIH", 28, 1, 60, 16) + socket.inet_pton(
        socket.AF_INET6, ip
    )


class TestNameCodec(unittest.TestCase):
    def test_encode_name(self):
        self.assertEqual(tcping.encode_name("example.com"), wire_name("example.com"))

    def test_empty_label_rejected(self):
        with self.assertRaises(ValueError):
            tcping.encode_name(".")

    def test_name_too_long_rejected(self):
        with self.assertRaises(ValueError):
            tcping.encode_name(".".join(["a" * 63] * 5) + ".com")

    def test_read_name_pointer_loop(self):
        with self.assertRaises(ValueError):
            tcping.read_name(b"\xc0\x00", 0)

    def test_reserved_label_type(self):
        with self.assertRaises(ValueError):
            tcping.read_name(b"\x40", 0)


class TestDnsResponse(unittest.TestCase):
    tid = 0x1234

    def parse(self, data, qname="example.com", qtype=1):
        return tcping.parse_dns_response(data, self.tid, qname, qtype)

    def test_a_record(self):
        data = response(self.tid, "example.com", 1, a_answer("93.184.216.34"), 1)
        self.assertEqual(self.parse(data), (["93.184.216.34"], []))

    def test_aaaa_record(self):
        data = response(self.tid, "example.com", 28, aaaa_answer("2606:4700::1111"), 1)
        self.assertEqual(self.parse(data, qtype=28), (["2606:4700::1111"], []))

    def test_cname_chain(self):
        target = wire_name("target.example.com")
        answer = (
            b"\xc0\x0c"
            + struct.pack("!HHIH", 5, 1, 60, len(target))
            + target
        )
        data = response(self.tid, "example.com", 1, answer, 1)
        self.assertEqual(self.parse(data), ([], ["target.example.com"]))

    def test_wrong_transaction_id_ignored(self):
        data = response(self.tid ^ 1, "example.com", 1, a_answer("1.2.3.4"), 1)
        self.assertEqual(self.parse(data), ([], []))

    def test_wrong_question_ignored(self):
        data = response(self.tid, "other.com", 1, a_answer("1.2.3.4"), 1)
        self.assertEqual(self.parse(data), ([], []))

    def test_answer_type_filtered_by_query(self):
        # AAAA 查询里混入 A 记录时不能把它当 IPv6 结果。
        data = response(self.tid, "example.com", 28, a_answer("1.2.3.4"), 1)
        self.assertEqual(self.parse(data, qtype=28), ([], []))

    def test_non_in_class_ignored(self):
        answer = b"\xc0\x0c" + struct.pack("!HHIH", 1, 3, 60, 4) + b"\x01\x02\x03\x04"
        data = response(self.tid, "example.com", 1, answer, 1)
        self.assertEqual(self.parse(data), ([], []))

    def test_truncated_answer_raises(self):
        data = response(self.tid, "example.com", 1, b"\xc0\x0c" + b"\x00" * 5, 1)
        with self.assertRaises(ValueError):
            self.parse(data)

    def test_not_a_response_ignored(self):
        data = response(self.tid, "example.com", 1, a_answer("1.2.3.4"), 1, flags=0x0100)
        self.assertEqual(self.parse(data), ([], []))


class TestDnsExchange(unittest.TestCase):
    def test_udp_exchange_uses_connected_socket(self):
        server = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        server.bind(("127.0.0.1", 0))
        port = server.getsockname()[1]
        received = {}

        def serve():
            data, addr = server.recvfrom(2048)
            received["data"] = data
            server.sendto(struct.pack("!H", 0x1234) + b"\x81\x80" + b"\x00" * 8, addr)
            server.close()

        threading.Thread(target=serve, daemon=True).start()
        packet = b"\x12\x34\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00"
        with mock.patch.object(
            tcping, "sockaddr", return_value=("127.0.0.1", port)
        ):
            data = tcping._dns_exchange_udp(packet, "127.0.0.1", 2, None)
        self.assertEqual(received["data"], packet)
        self.assertEqual(len(data), 12)

    def test_tcp_exchange_length_prefix(self):
        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        port = server.getsockname()[1]
        payload = b"\x00" * 12

        def serve():
            conn, _ = server.accept()
            length = struct.unpack("!H", tcping._recv_exact(conn, 2))[0]
            tcping._recv_exact(conn, length)
            conn.sendall(struct.pack("!H", len(payload)) + payload)
            conn.close()
            server.close()

        threading.Thread(target=serve, daemon=True).start()
        with mock.patch.object(
            tcping, "sockaddr", return_value=("127.0.0.1", port)
        ):
            data = tcping._dns_exchange_tcp(b"query", "127.0.0.1", 2, None)
        self.assertEqual(data, payload)

    def test_truncated_udp_falls_back_to_tcp(self):
        tid = 0x1234
        truncated = response(tid, "example.com", 1, flags=0x8380)
        full = response(tid, "example.com", 1, a_answer("1.2.3.4"), 1)
        with mock.patch.object(tcping.random, "randrange", return_value=tid):
            with mock.patch.object(
                tcping, "_dns_exchange_udp", return_value=truncated
            ) as udp:
                with mock.patch.object(
                    tcping, "_dns_exchange_tcp", return_value=full
                ) as tcp:
                    self.assertEqual(
                        tcping.dns_query("example.com", 1, "1.1.1.1", 1),
                        (["1.2.3.4"], []),
                    )
        udp.assert_called_once()
        tcp.assert_called_once()


class TestArgs(unittest.TestCase):
    def test_list_interfaces_sentinel(self):
        self.assertIs(tcping.parse_args(["-L"]), tcping.LIST_INTERFACES)
        self.assertIs(tcping.parse_args(["--list-interfaces"]), tcping.LIST_INTERFACES)

    def test_dns_value_is_consumed_not_treated_as_list(self):
        with self.assertRaises(SystemExit):
            tcping.parse_args(["--dns", "-L", "example.com", "443"])

    def test_ipv6_dns_server_accepted(self):
        parsed = tcping.parse_args(
            ["--dns", "2606:4700:4700::1111", "example.com", "443"]
        )
        self.assertEqual(parsed[8], ["2606:4700:4700::1111"])

    def test_hostname_dns_server_rejected(self):
        with self.assertRaises(SystemExit):
            tcping.parse_args(["--dns", "dns.google", "example.com", "443"])

    def test_non_finite_timeout_rejected(self):
        for value in ("nan", "inf", "-inf", "1e400"):
            with self.assertRaises(SystemExit):
                tcping.parse_args(["127.0.0.1", "443", "-t", value])

    def test_non_finite_interval_rejected(self):
        for value in ("nan", "inf", "1e400"):
            with self.assertRaises(SystemExit):
                tcping.parse_args(["127.0.0.1", "443", "-i", value])

    def test_zero_interval_rejected(self):
        with self.assertRaises(SystemExit):
            tcping.parse_args(["127.0.0.1", "443", "-i", "0"])

    def test_oversized_interface_index_rejected(self):
        with self.assertRaises(ValueError):
            tcping.interface_index(str(tcping.MAX_INTERFACE_INDEX + 1))

    def test_ipv6_scope_helpers(self):
        self.assertEqual(tcping.literal_ip("fe80::1%eth0"), ("fe80::1%eth0", 6))
        self.assertEqual(tcping.sockaddr("::1%1", 80), ("::1", 80, 0, 1))
        self.assertEqual(tcping.sockaddr("127.0.0.1", 80), ("127.0.0.1", 80))


class TestProbe(unittest.TestCase):
    def test_local_tcp_success(self):
        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        port = server.getsockname()[1]

        def accept_once():
            conn, _ = server.accept()
            conn.close()
            server.close()

        import threading

        threading.Thread(target=accept_once, daemon=True).start()
        ok, rtt, err = tcping.probe("127.0.0.1", port, 2)
        self.assertTrue(ok, err)
        self.assertIsInstance(rtt, float)
        self.assertIsNone(err)

    def test_closed_port_fails(self):
        probe = socket.socket()
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
        probe.close()
        ok, rtt, err = tcping.probe("127.0.0.1", port, 1)
        self.assertFalse(ok)
        self.assertIsNone(rtt)
        self.assertTrue(err)


class TestMain(unittest.TestCase):
    def run_main(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = tcping.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_usage_error_has_no_stray_code(self):
        code, _, err = self.run_main([])
        self.assertEqual(code, 2)
        self.assertNotIn("2", err)

    def test_bad_timeout_is_clean(self):
        code, _, err = self.run_main(["127.0.0.1", "443", "-t", "nan"])
        self.assertEqual(code, 2)
        self.assertNotIn("Traceback", err)

    def test_huge_interface_is_clean(self):
        code, _, err = self.run_main(
            ["-I", "99999999999999999999", "127.0.0.1", "443"]
        )
        self.assertEqual(code, 2)
        self.assertNotIn("Traceback", err)

    def test_literal_fake_ip_is_probed(self):
        with mock.patch.object(tcping, "probe", return_value=(False, None, "test")):
            code, out, err = self.run_main(
                ["198.18.0.1", "9", "-c", "1", "--no-color"]
            )
        self.assertEqual(code, 1)
        self.assertNotIn("fake-ip", err)
        self.assertIn("TCPinging 198.18.0.1", out)

    def test_dns_interrupt_returns_130(self):
        with mock.patch.object(tcping, "resolve", side_effect=KeyboardInterrupt):
            code, _, _ = self.run_main(["example.com", "443", "-c", "1"])
        self.assertEqual(code, 130)

    def test_reply_line_contains_host_and_ip(self):
        with mock.patch.object(tcping, "resolve", return_value=["127.0.0.1"]):
            with mock.patch.object(tcping, "probe", return_value=(True, 1.25, None)):
                code, out, _ = self.run_main(
                    ["example.com", "443", "-c", "1", "--no-color"]
                )
        self.assertEqual(code, 0)
        self.assertIn("Reply from example.com (127.0.0.1)", out)

    def test_json_stats_are_incremental(self):
        with mock.patch.object(tcping, "probe", return_value=(True, 2.5, None)):
            code, out, _ = self.run_main(
                ["127.0.0.1", "443", "-c", "2", "-i", "0.01", "-j"]
            )
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual(len(data["probes"]), 2)
        self.assertEqual(data["summary"]["sent"], 2)
        self.assertEqual(data["summary"]["received"], 2)
        self.assertEqual(data["summary"]["min_ms"], 2.5)
        self.assertEqual(data["summary"]["avg_ms"], 2.5)
        self.assertEqual(data["summary"]["max_ms"], 2.5)


class TestCliSubprocess(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, "tcping.py", *args],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=20,
        )

    def test_version(self):
        proc = self.run_cli("-v")
        self.assertEqual(proc.returncode, 0)
        self.assertIn("tcping", proc.stdout)

    def test_bad_timeout_has_no_traceback(self):
        proc = self.run_cli("127.0.0.1", "443", "-t", "inf")
        self.assertEqual(proc.returncode, 2)
        self.assertNotIn("Traceback", proc.stderr)

    def test_dns_hostname_rejected(self):
        proc = self.run_cli("--dns", "dns.google", "example.com", "443")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("字面量", proc.stderr)


if __name__ == "__main__":
    unittest.main()
