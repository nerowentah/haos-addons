"""Tests for the country filter: the decision, the request handling, and a real proxy against a local upstream."""

from __future__ import annotations

import socket
import sys
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "rootfs" / "app"))

import geofilter
import origin_tls
import reach

ALL = frozenset[str]()


class AllowedTest(unittest.TestCase):
    def test_no_lists_allow_everyone(self) -> None:
        for country in ("MY", "XX", "", None):
            self.assertTrue(geofilter.allowed(country, ALL, ALL))

    def test_an_allow_list_refuses_the_rest_including_unknown_and_tor(self) -> None:
        allow = frozenset({"MY", "SG"})
        self.assertTrue(geofilter.allowed("my", allow, ALL))
        for country in ("US", "XX", "T1", "", None):
            self.assertFalse(geofilter.allowed(country, allow, ALL))

    def test_a_block_list_refuses_only_its_countries(self) -> None:
        self.assertFalse(geofilter.allowed("CN", ALL, frozenset({"CN"})))
        self.assertTrue(geofilter.allowed("MY", ALL, frozenset({"CN"})))
        self.assertTrue(geofilter.allowed(None, ALL, frozenset({"CN"})))

    def test_block_wins_over_allow(self) -> None:
        self.assertFalse(geofilter.allowed("MY", frozenset({"MY"}), frozenset({"MY"})))


class ParseTest(unittest.TestCase):
    def test_parse_and_forward(self) -> None:
        head = b"GET /api/?x=1 HTTP/1.1\r\nHost: h\r\ncf-ipcountry: my\r\nConnection: keep-alive\r\nUser-Agent: ua"
        request = geofilter.parse_head(head)
        assert request is not None
        self.assertEqual((request.path, request.country, request.agent, request.upgrade), ("/api/", "MY", "ua", False))
        forwarded = geofilter.forward_head(request)
        self.assertNotIn(b"onnection", forwarded)  # kept alive: no connection header either way
        self.assertNotIn(b"keep-alive", forwarded)
        self.assertTrue(forwarded.endswith(b"\r\n\r\n"))

    def test_close_is_passed_on_and_http_10_means_close(self) -> None:
        for head in (b"GET / HTTP/1.1\r\nConnection: close", b"GET / HTTP/1.0\r\nHost: h"):
            request = geofilter.parse_head(head)
            assert request is not None
            self.assertTrue(request.close)
            self.assertIn(b"Connection: close\r\n", geofilter.forward_head(request))

    def test_conflicting_framing_is_bad(self) -> None:
        for head in (
            b"POST / HTTP/1.1\r\nContent-Length: 4\r\nTransfer-Encoding: chunked",
            b"POST / HTTP/1.1\r\nContent-Length: 4\r\nContent-Length: 5",
            b"POST / HTTP/1.1\r\nContent-Length: x",
            b"POST / HTTP/1.1\r\nTransfer-Encoding: gzip, chunked",
        ):
            request = geofilter.parse_head(head)
            assert request is not None
            self.assertTrue(request.bad, head)

    def test_an_upgrade_is_kept(self) -> None:
        request = geofilter.parse_head(b"GET /ws HTTP/1.1\r\nUpgrade: websocket\r\nConnection: Upgrade")
        assert request is not None
        self.assertTrue(request.upgrade)
        self.assertIn(b"Connection: Upgrade", geofilter.forward_head(request))

    def test_garbage_is_rejected(self) -> None:
        self.assertIsNone(geofilter.parse_head(b"hello"))
        self.assertIsNone(geofilter.parse_head(b"GET / HTTP/1.1\r\nno colon here"))


class Upstream:
    """A tiny HTTP server that echoes the request line, and a websocket-like echo after an Upgrade."""

    def __init__(self) -> None:
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(5)
        self.port = int(self.sock.getsockname()[1])
        self.heads: list[bytes] = []
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(conn,), daemon=True).start()

    def _one(self, conn: socket.socket) -> None:
        with conn:
            data = b""
            while b"\r\n\r\n" not in data:
                chunk = conn.recv(4096)
                if not chunk:
                    return
                data += chunk
            head, _, rest = data.partition(b"\r\n\r\n")
            self.heads.append(head)
            if b"upgrade: websocket" in head.lower():
                conn.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\n")
                while chunk := conn.recv(4096):
                    conn.sendall(b"echo:" + chunk)
                return
            length = 0
            for line in head.split(b"\r\n"):
                if line.lower().startswith(b"content-length:"):
                    length = int(line.split(b":")[1])
            while len(rest) < length:
                rest += conn.recv(4096)
            body = b"hello " + rest
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\nConnection: close\r\n\r\n" % len(body) + body)

    def close(self) -> None:
        self.sock.close()


def fetch(port: int, request: bytes) -> bytes:
    with socket.create_connection(("127.0.0.1", port), timeout=5) as conn:
        conn.sendall(request)
        out = b""
        while chunk := conn.recv(4096):
            out += chunk
        return out


class KeepAliveUpstream:
    """An HTTP/1.1 server that answers many requests per connection and counts the connections it accepted."""

    def __init__(self) -> None:
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(5)
        self.port = int(self.sock.getsockname()[1])
        self.connections = 0
        self.requests: list[bytes] = []
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            self.connections += 1
            threading.Thread(target=self._one, args=(conn,), daemon=True).start()

    def _one(self, conn: socket.socket) -> None:  # noqa: PLR0912 - one branch per canned path
        with conn:
            data = b""
            while True:
                while b"\r\n\r\n" not in data:
                    chunk = conn.recv(4096)
                    if not chunk:
                        return
                    data += chunk
                head, _, data = data.partition(b"\r\n\r\n")
                self.requests.append(head)
                line = head.split(b"\r\n")[0]
                length = 0
                for header in head.split(b"\r\n"):
                    if header.lower().startswith(b"content-length:"):
                        length = int(header.split(b":")[1])
                if b"transfer-encoding: chunked" in head.lower():
                    while b"0\r\n\r\n" not in data:
                        data += conn.recv(4096)
                    data = data.split(b"0\r\n\r\n", 1)[1]
                else:
                    while len(data) < length:
                        data += conn.recv(4096)
                    data = data[length:]
                path = line.split(b" ")[1]
                if path == b"/drop":  # answers, then closes without saying so (an idle timeout)
                    conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
                    return
                if path == b"/chunked":
                    conn.sendall(
                        b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n3\r\nabc\r\n2\r\nde\r\n0\r\n\r\n"
                    )
                elif path == b"/304":
                    conn.sendall(b"HTTP/1.1 304 Not Modified\r\nContent-Length: 99\r\n\r\n")
                elif line.startswith(b"HEAD"):
                    conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 99\r\n\r\n")
                elif path == b"/bye":
                    conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 3\r\nConnection: close\r\n\r\nbye")
                    return
                else:
                    body = path + b"|" + str(length).encode()
                    conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % len(body) + body)

    def close(self) -> None:
        self.sock.close()


def read_response(conn: socket.socket, buffer: bytes = b"", *, head_only: bool = False) -> tuple[bytes, bytes]:
    """One response off a kept-alive socket: ``(raw message, bytes left over)``."""

    while b"\r\n\r\n" not in buffer:
        buffer += conn.recv(4096)
    head, _, rest = buffer.partition(b"\r\n\r\n")
    lower = head.lower()
    if head_only or b" 304 " in head.split(b"\r\n")[0]:
        return head + b"\r\n\r\n", rest
    if b"transfer-encoding: chunked" in lower:
        while not rest.endswith(b"0\r\n\r\n"):
            rest += conn.recv(4096)
        return head + b"\r\n\r\n" + rest, b""
    length = int(lower.split(b"content-length:")[1].split(b"\r\n")[0])
    while len(rest) < length:
        rest += conn.recv(4096)
    return head + b"\r\n\r\n" + rest[:length], rest[length:]


class KeepAliveTest(unittest.TestCase):
    def setUp(self) -> None:
        self.upstream = KeepAliveUpstream()
        self.addCleanup(self.upstream.close)
        self.filter = geofilter.GeoFilter(port=0)
        self.filter.set_upstream(origin_tls.Origin(f"http://127.0.0.1:{self.upstream.port}"))
        self.filter.start()
        self.addCleanup(self.filter.stop)

    def conn(self) -> socket.socket:
        conn = socket.create_connection(("127.0.0.1", self.filter.port), timeout=5)
        self.addCleanup(conn.close)
        return conn

    @staticmethod
    def request(path: str, country: str = "MY", method: str = "GET", extra: str = "", body: bytes = b"") -> bytes:
        return (
            f"{method} {path} HTTP/1.1\r\nHost: h\r\nCF-IPCountry: {country}\r\n{extra}"
            f"Content-Length: {len(body)}\r\n\r\n"
        ).encode() + body

    def test_many_requests_share_one_connection_each_side(self) -> None:
        conn = self.conn()
        left = b""
        for index in range(5):
            conn.sendall(self.request(f"/p{index}"))
            reply, left = read_response(conn, left)
            self.assertTrue(reply.endswith(f"/p{index}|0".encode()))
        self.assertEqual(self.upstream.connections, 1)
        self.assertEqual(len(self.upstream.requests), 5)

    def test_bodies_and_chunked_responses_keep_the_connection_usable(self) -> None:
        conn = self.conn()
        conn.sendall(self.request("/a", method="POST", body=b"12345"))
        reply, left = read_response(conn)
        self.assertTrue(reply.endswith(b"/a|5"))
        conn.sendall(self.request("/chunked"))
        reply, left = read_response(conn, left)
        self.assertTrue(reply.endswith(b"3\r\nabc\r\n2\r\nde\r\n0\r\n\r\n"))
        conn.sendall(self.request("/b"))
        reply, left = read_response(conn, left)
        self.assertTrue(reply.endswith(b"/b|0"))
        self.assertEqual(self.upstream.connections, 1)

    def test_chunked_request_bodies_are_relayed(self) -> None:
        conn = self.conn()
        conn.sendall(
            b"POST /up HTTP/1.1\r\nHost: h\r\nCF-IPCountry: MY\r\nTransfer-Encoding: chunked\r\n\r\n"
            b"4\r\ndata\r\n0\r\n\r\n"
        )
        reply, left = read_response(conn)
        self.assertIn(b"200 OK", reply)
        conn.sendall(self.request("/after"))
        reply, _ = read_response(conn, left)
        self.assertTrue(reply.endswith(b"/after|0"))
        self.assertEqual(self.upstream.connections, 1)

    def test_head_and_304_carry_no_body(self) -> None:
        conn = self.conn()
        conn.sendall(self.request("/x", method="HEAD"))
        _, left = read_response(conn, head_only=True)
        conn.sendall(self.request("/304"))
        _, left = read_response(conn, left)
        conn.sendall(self.request("/y"))
        reply, _ = read_response(conn, left)
        self.assertTrue(reply.endswith(b"/y|0"))

    def test_every_request_on_a_connection_is_judged_by_its_own_country(self) -> None:
        self.filter.set_rules(["MY"], [])
        conn = self.conn()
        conn.sendall(self.request("/ok", "MY"))
        reply, _ = read_response(conn)
        self.assertIn(b"200 OK", reply)
        conn.sendall(self.request("/no", "US"))
        self.assertIn(b"403 Forbidden", conn.recv(4096))
        self.assertEqual([r.split(b"\r\n")[0] for r in self.upstream.requests], [b"GET /ok HTTP/1.1"])

    def test_a_closing_upstream_ends_the_visitor_connection_and_the_next_one_works(self) -> None:
        conn = self.conn()
        conn.sendall(self.request("/bye"))
        reply, _ = read_response(conn)
        self.assertIn(b"Connection: close", reply)
        self.assertEqual(conn.recv(4096), b"")  # the visitor connection ends with it
        other = self.conn()
        other.sendall(self.request("/next"))
        reply, _ = read_response(other)
        self.assertTrue(reply.endswith(b"/next|0"))

    def test_an_upstream_that_dropped_the_idle_connection_is_retried(self) -> None:
        conn = self.conn()
        conn.sendall(self.request("/drop"))
        reply, left = read_response(conn)
        self.assertTrue(reply.endswith(b"ok"))
        conn.sendall(self.request("/two"))
        reply, _ = read_response(conn, left)
        self.assertTrue(reply.endswith(b"/two|0"))
        self.assertEqual(self.upstream.connections, 2)

    def test_visitors_share_the_upstream_connections(self) -> None:
        for index in range(4):  # four separate visitor connections, one after another
            conn = self.conn()
            conn.sendall(self.request(f"/v{index}"))
            reply, _ = read_response(conn)
            self.assertTrue(reply.endswith(f"/v{index}|0".encode()))
            conn.close()
        self.assertEqual(self.upstream.connections, 1)

    def test_concurrent_requests_use_separate_upstream_connections_then_pool_them(self) -> None:
        first, second = self.conn(), self.conn()
        first.sendall(self.request("/a"))
        second.sendall(self.request("/b"))
        read_response(first)
        read_response(second)
        self.assertLessEqual(self.upstream.connections, 2)
        before = self.upstream.connections
        third = self.conn()
        third.sendall(self.request("/c"))
        read_response(third)
        self.assertEqual(self.upstream.connections, before)

    def test_a_new_upstream_discards_pooled_connections(self) -> None:
        conn = self.conn()
        conn.sendall(self.request("/one"))
        read_response(conn)
        other = KeepAliveUpstream()
        self.addCleanup(other.close)
        self.filter.set_upstream(origin_tls.Origin(f"http://127.0.0.1:{other.port}"))
        conn.sendall(self.request("/two"))
        reply, _ = read_response(conn)
        self.assertTrue(reply.endswith(b"/two|0"))
        self.assertEqual([r.split(b"\r\n")[0] for r in other.requests], [b"GET /two HTTP/1.1"])

    def test_conflicting_lengths_are_a_400(self) -> None:
        reply = fetch(
            self.filter.port,
            b"POST / HTTP/1.1\r\nHost: h\r\nContent-Length: 4\r\nTransfer-Encoding: chunked\r\n\r\n",
        )
        self.assertIn(b"400 Bad Request", reply)
        self.assertEqual(self.upstream.requests, [])


class ProxyTest(unittest.TestCase):
    def setUp(self) -> None:
        self.upstream = Upstream()
        self.addCleanup(self.upstream.close)
        self.filter = geofilter.GeoFilter(port=0)
        self.filter.set_upstream(origin_tls.Origin(f"http://127.0.0.1:{self.upstream.port}"))
        self.filter.start()
        self.addCleanup(self.filter.stop)

    def get(self, country: str | None, path: str = "/", agent: str = "x", body: bytes = b"") -> bytes:
        header = f"CF-IPCountry: {country}\r\n" if country is not None else ""
        method = "POST" if body else "GET"
        request = (
            f"{method} {path} HTTP/1.1\r\nHost: h\r\nUser-Agent: {agent}\r\n{header}Content-Length: {len(body)}\r\n\r\n"
        ).encode() + body
        return fetch(self.filter.port, request)

    def test_everything_passes_without_lists(self) -> None:
        self.assertIn(b"200 OK", self.get(None))

    def test_allowed_country_is_proxied_with_its_body(self) -> None:
        self.filter.set_rules(["MY"], [])
        reply = self.get("MY", body=b"data")
        self.assertIn(b"200 OK", reply)
        self.assertTrue(reply.endswith(b"hello data"))
        self.assertNotIn(b"Connection: close", self.upstream.heads[-1])

    def test_other_countries_get_403_and_never_reach_the_upstream(self) -> None:
        self.filter.set_rules(["MY"], [])
        for country in ("US", "XX", None):
            self.assertIn(b"403 Forbidden", self.get(country))
        self.assertEqual(self.upstream.heads, [])
        self.assertEqual(self.filter.blocked, 3)
        self.assertEqual(self.filter.last_country, "?")

    def test_the_apps_own_check_is_answered_with_401_not_proxied(self) -> None:
        self.filter.set_rules(["MY"], [])
        self.assertIn(b"401 Unauthorized", self.get("US", "/api/", reach.USER_AGENT))
        self.assertIn(b"403 Forbidden", self.get("US", "/other", reach.USER_AGENT))
        self.assertIn(b"403 Forbidden", self.get("US", "/api/", "spoofed"))
        self.assertEqual(self.upstream.heads, [])

    def test_rules_change_without_a_restart(self) -> None:
        self.filter.set_rules(["MY"], [])
        self.assertIn(b"403", self.get("SG"))
        self.filter.set_rules(["MY", "SG"], ["SG"])
        self.assertIn(b"403", self.get("SG"))
        self.filter.set_rules(["MY", "SG"], [])
        self.assertIn(b"200 OK", self.get("SG"))

    def test_upgrade_connections_are_piped(self) -> None:
        with socket.create_connection(("127.0.0.1", self.filter.port), timeout=5) as conn:
            conn.sendall(b"GET /ws HTTP/1.1\r\nHost: h\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\n")
            first = conn.recv(4096)
            self.assertIn(b"101", first)
            conn.sendall(b"ping")
            self.assertEqual(conn.recv(4096), b"echo:ping")

    def test_an_unreachable_upstream_is_a_502(self) -> None:
        self.upstream.close()
        self.filter.set_upstream(origin_tls.Origin("http://127.0.0.1:1"))
        self.assertIn(b"502 Bad Gateway", self.get(None))

    def test_a_bad_request_is_a_400(self) -> None:
        self.assertIn(b"400 Bad Request", fetch(self.filter.port, b"nonsense\r\n\r\n"))


if __name__ == "__main__":
    unittest.main()
