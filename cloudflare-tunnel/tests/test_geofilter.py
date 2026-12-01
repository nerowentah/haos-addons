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
        self.assertIn(b"Connection: close\r\n", forwarded)
        self.assertNotIn(b"keep-alive", forwarded)
        self.assertTrue(forwarded.endswith(b"\r\n\r\n"))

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
        self.assertIn(b"Connection: close", self.upstream.heads[-1])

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
