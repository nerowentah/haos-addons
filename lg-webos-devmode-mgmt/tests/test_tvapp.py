"""Tests for the DevMode Companion client, against a fake companion on localhost."""

from __future__ import annotations

import json
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import ClassVar

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "rootfs" / "app"))

import redact
import tvapp

SECRET = "ABCDEFGHJKLM"  # noqa: S105 - a test value
TOKEN = "t" * 64


class FakeApp(BaseHTTPRequestHandler):
    """Answers like the companion; ``routes`` maps a path to (status, body bytes) and is set per test."""

    routes: ClassVar[dict[str, tuple[int, bytes]]] = {}
    seen_auth: ClassVar[list[str | None]] = []

    def do_GET(self) -> None:
        type(self).seen_auth.append(self.headers.get("Authorization"))
        status, body = type(self).routes.get(self.path, (404, b'{"error":"not_found"}'))
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        pass


class Served:
    """A running fake companion: ``with Served(routes) as app:``."""

    def __init__(self, routes: dict[str, tuple[int, bytes]]) -> None:
        FakeApp.routes = routes
        FakeApp.seen_auth = []
        self.server = HTTPServer(("127.0.0.1", 0), FakeApp)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self) -> tvapp.App:
        self.thread.start()
        return tvapp.App(host=redact.Secret("127.0.0.1"), port=self.server.server_port, secret=redact.Secret(SECRET))

    def __exit__(self, *exc: object) -> None:
        self.server.shutdown()
        self.server.server_close()


def ok(payload: object) -> tuple[int, bytes]:
    return 200, json.dumps(payload).encode()


STATS = {
    "v": 1,
    "mode": "native",
    "webos": "6.1.0",
    "devmode": True,
    "remain_hours": 980.2,
    "token_present": True,
    "uptime_s": 60,
    "rss_kb": 2100,
    "last_error": None,
}


class SecretTests(unittest.TestCase):
    def test_validates_the_pairing_secret(self) -> None:
        self.assertTrue(tvapp.valid_secret(SECRET))
        self.assertFalse(tvapp.valid_secret("ABCDEFGHJKL"))
        self.assertFalse(tvapp.valid_secret("ABCDEFGHJKLO"))  # no O in the alphabet
        self.assertFalse(tvapp.valid_secret("abcdefghjklm"))

    def test_normalizes_what_the_tv_shows(self) -> None:
        self.assertEqual(tvapp.normalize_secret(" abcd-efgh-jklm "), SECRET)


class ReadTokenTests(unittest.TestCase):
    def test_returns_the_token_and_sends_the_secret(self) -> None:
        with Served({"/v1/token": ok({"token": TOKEN})}) as app:
            self.assertEqual(tvapp.read_token(app), TOKEN)
        self.assertEqual(FakeApp.seen_auth, [f"Bearer {SECRET}"])

    def test_rejects_something_that_is_not_a_token(self) -> None:
        with Served({"/v1/token": ok({"token": "short"})}) as app, self.assertRaises(tvapp.AppProtocolError):
            tvapp.read_token(app)

    def test_maps_the_error_answers(self) -> None:
        cases: list[tuple[int, dict[str, str], type[tvapp.AppError]]] = [
            (401, {"error": "unauthorized"}, tvapp.AppAuthError),
            (429, {"error": "locked"}, tvapp.AppAuthError),
            (404, {"error": "no_token"}, tvapp.AppNoTokenError),
            (404, {"error": "token_unavailable"}, tvapp.AppTokenUnavailableError),
            (500, {"error": "internal"}, tvapp.AppProtocolError),
        ]
        for status, body, expected in cases:
            with (
                self.subTest(status=status, error=body["error"]),
                Served({"/v1/token": (status, json.dumps(body).encode())}) as app,
                self.assertRaises(expected),
            ):
                tvapp.read_token(app)

    def test_not_json_and_not_an_object_are_protocol_errors(self) -> None:
        for body in (b"<html>", b"[1,2]", b""):
            with (
                self.subTest(body=body),
                Served({"/v1/token": (200, body)}) as app,
                self.assertRaises(tvapp.AppProtocolError),
            ):
                tvapp.read_token(app)

    def test_oversized_answer_is_refused(self) -> None:
        big = b'{"token":"' + b"a" * (tvapp.MAX_RESPONSE_BYTES + 10) + b'"}'
        with Served({"/v1/token": (200, big)}) as app, self.assertRaises(tvapp.AppProtocolError):
            tvapp.read_token(app)

    def test_unreachable_when_nothing_listens(self) -> None:
        with Served({}) as app:
            dead = tvapp.App(host=app.host, port=1, secret=app.secret)  # nothing listens on port 1
            with self.assertRaises(tvapp.AppUnreachableError):
                tvapp.read_token(dead)

    def test_the_token_is_masked_in_logs_afterwards(self) -> None:
        with Served({"/v1/token": ok({"token": "m" * 48})}) as app:
            tvapp.read_token(app)
        self.assertNotIn("m" * 48, redact.scrub(f"token is {'m' * 48}"))


class PingTests(unittest.TestCase):
    def test_ping_sends_the_secret_and_reads_nothing_else(self) -> None:
        with Served({"/v1/ping": ok({"ok": True})}) as app:
            tvapp.ping(app)
        self.assertEqual(FakeApp.seen_auth, [f"Bearer {SECRET}"])

    def test_maps_the_error_answers(self) -> None:
        cases: list[tuple[int, type[tvapp.AppError]]] = [
            (401, tvapp.AppAuthError),
            (429, tvapp.AppAuthError),
            (404, tvapp.AppProtocolError),  # an older companion without /v1/ping
            (200, tvapp.AppProtocolError),  # not {"ok": true}
        ]
        for status, expected in cases:
            body = b"{}"
            with self.subTest(status=status), Served({"/v1/ping": (status, body)}) as app, self.assertRaises(expected):
                tvapp.ping(app)


class ReadStatsTests(unittest.TestCase):
    def test_reads_every_field(self) -> None:
        with Served({"/v1/stats": ok(STATS)}) as app:
            stats = tvapp.read_stats(app)
        self.assertEqual(
            stats,
            tvapp.AppStats(
                mode="native",
                webos="6.1.0",
                devmode=True,
                remain_hours=980.2,
                token_present=True,
                uptime_s=60,
                rss_kb=2100,
                last_error=None,
            ),
        )
        self.assertEqual(FakeApp.seen_auth, [None], "stats need no secret")
        self.assertEqual((stats.token_reads, stats.last_token_read_s), (None, None), "older apps do not report them")

    def test_reads_the_token_counters(self) -> None:
        with Served({"/v1/stats": ok({**STATS, "token_reads": 4, "last_token_read_s": 9})}) as app:
            stats = tvapp.read_stats(app)
        self.assertEqual((stats.token_reads, stats.last_token_read_s), (4, 9))

    def test_nulls_and_unknown_fields_are_tolerated(self) -> None:
        payload = {"v": 1, "mode": "js", "devmode": None, "remain_hours": None, "token_present": False, "new": 1}
        with Served({"/v1/stats": ok(payload)}) as app:
            stats = tvapp.read_stats(app)
        self.assertIsNone(stats.devmode)
        self.assertIsNone(stats.remain_hours)
        self.assertIsNone(stats.webos)
        self.assertFalse(stats.token_present)

    def test_other_versions_and_booleans_as_numbers_are_refused_or_ignored(self) -> None:
        with Served({"/v1/stats": ok({**STATS, "v": 2})}) as app, self.assertRaises(tvapp.AppProtocolError):
            tvapp.read_stats(app)
        with Served({"/v1/stats": ok({**STATS, "remain_hours": True})}) as app:
            self.assertIsNone(tvapp.read_stats(app).remain_hours)


class UrlTests(unittest.TestCase):
    def test_brackets_an_ipv6_host(self) -> None:
        app = tvapp.App(host=redact.Secret("fe80::1"), port=9981, secret=redact.Secret(SECRET))
        self.assertEqual(tvapp._url(app, "/v1/stats"), "http://[fe80::1]:9981/v1/stats")


if __name__ == "__main__":
    unittest.main()
