"""Tests for HTTP error statuses, rate limits (Retry-After) and the portal error back-off."""

from __future__ import annotations

import sys
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "rootfs" / "app"))

import config
import main
import maintenance
import mytnb
from meter import MYT
from redact import Secret

HOUR = 3600


def at(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=MYT)


class _Client:
    def __init__(self, response: mytnb._Response) -> None:
        self.response = response

    def open(self, url: str, body: bytes | None, headers: dict[str, str]) -> mytnb._Response:  # noqa: ARG002
        return self.response

    def close(self) -> None:
        pass


def _session_answering(status: int, retry_after: float | None = None) -> mytnb.MyTnbSession:
    session = mytnb.MyTnbSession("you@example.com", "pw", "123456789012")
    response = mytnb._Response(status=status, body="{}", content_type="application/json", retry_after=retry_after)
    session._client = cast("mytnb._KeepAliveClient", _Client(response))
    return session


class StatusErrorTest(unittest.TestCase):
    def test_http_500_names_the_step_and_meaning(self) -> None:
        with self.assertRaises(mytnb.HttpStatusError) as ctx:
            _session_answering(500)._send_raw("https://smartliving.example/login", step="handoff")
        err = ctx.exception
        self.assertNotIsInstance(err, mytnb.RateLimitError)
        self.assertIsInstance(err, mytnb.PortalError)  # still a transient portal error
        self.assertEqual((err.status, err.step), (500, "handoff"))
        self.assertEqual(str(err), "Portal step 'handoff' returned HTTP 500 (server error on myTNB's side)")

    def test_http_429_is_a_rate_limit_with_retry_after(self) -> None:
        with self.assertRaises(mytnb.RateLimitError) as ctx:
            _session_answering(429, retry_after=120)._send_raw("https://smartliving.example/x", step="usage 1")
        self.assertEqual(ctx.exception.retry_after, 120)
        self.assertIn("rate limiting", str(ctx.exception))

    def test_meanings(self) -> None:
        self.assertIn("portal may have changed", mytnb.describe_status(404))
        self.assertEqual(mytnb.describe_status(599), "server error on myTNB's side")
        self.assertEqual(mytnb.describe_status(418), "request rejected by myTNB")

    def test_parse_retry_after(self) -> None:
        now = datetime(2026, 12, 16, 8, 0, tzinfo=UTC)
        self.assertEqual(mytnb.parse_retry_after("90"), 90)
        self.assertEqual(mytnb.parse_retry_after("Wed, 16 Dec 2026 08:05:00 GMT", now), 300)
        self.assertEqual(mytnb.parse_retry_after("Wed, 16 Dec 2026 07:00:00 GMT", now), 0)  # in the past
        self.assertEqual(mytnb.parse_retry_after("999999"), mytnb.MAX_RETRY_AFTER_SECONDS)
        self.assertIsNone(mytnb.parse_retry_after("soon"))
        self.assertIsNone(mytnb.parse_retry_after(None))


class _FakeApp:
    config = config.Config(
        portal_interval_hours=6,
        meter_poll_seconds=60,
        afa_rate=0.0,
        calendarific_api_key=Secret(""),
        extra_holidays=(),
        notify_on_failure=True,
        accounts=(),
        maintenance_windows=tuple(maintenance.parse_windows(None)),
    )
    maintenance_until = main.App.maintenance_until
    next_day_sync = main.App.next_day_sync


def _runtime() -> main.AccountRuntime:
    account = config.load_config(
        {
            "mytnb_username": "you@example.com",
            "mytnb_password": "x",
            "accounts": [
                {"name": "Home", "tariff": "general", "billing_start_day": 1, "account_number": "123456789012"}
            ],
        }
    ).accounts[0]
    return main.AccountRuntime(account=account)


class ErrorBackoffTest(unittest.TestCase):
    def setUp(self) -> None:
        self.app = cast("main.App", _FakeApp())
        self.runtime = _runtime()

    def retry(self, err: mytnb.MyTnbError, interval: int = 6 * HOUR) -> int:
        return main.App._error_retry_seconds(self.app, self.runtime, err, interval)

    def test_backoff_doubles_then_waits_for_next_day(self) -> None:
        err = mytnb.HttpStatusError(500, "handoff")
        for expected in (0.5, 1, 2, 4):
            delay = self.retry(err)
            self.assertAlmostEqual(delay / HOUR, expected, delta=expected * 0.11)  # ±10% jitter
        self.assertEqual(self.runtime.error_backoff.attempts, main.ERROR_RETRIES_PER_DAY)
        next_day = self.retry(err)
        now = datetime.now(MYT)
        expected = (self.app.next_day_sync(now) - now).total_seconds()
        self.assertGreaterEqual(next_day, expected + 50)  # plus the resume jitter
        self.assertLessEqual(next_day, expected + 610)
        self.assertEqual(self.runtime.error_backoff.attempts, 0)  # the next day starts a fresh back-off

    def test_backoff_never_exceeds_the_sync_interval(self) -> None:
        err = mytnb.HttpStatusError(502, "dashboard 1")
        self.retry(err, interval=HOUR)
        self.assertLessEqual(self.retry(err, interval=HOUR), HOUR)
        self.assertLessEqual(self.retry(err, interval=HOUR), HOUR)

    def test_retry_after_is_respected(self) -> None:
        delay = self.retry(mytnb.RateLimitError(429, "usage 1", retry_after=3 * HOUR))
        self.assertEqual(delay, 3 * HOUR)
        short = self.retry(mytnb.RateLimitError(429, "usage 1", retry_after=10))
        self.assertGreater(short, 10)  # the back-off is longer than a short Retry-After

    def test_next_day_sync_skips_the_maintenance_window(self) -> None:
        self.assertEqual(self.app.next_day_sync(at("2026-12-16 08:00")), at("2026-12-17 06:00"))
        self.assertEqual(self.app.next_day_sync(at("2026-12-16 23:30")), at("2026-12-17 06:00"))

    def test_next_day_sync_without_windows_is_midnight(self) -> None:
        class NoWindows(_FakeApp):
            config = config.Config(
                portal_interval_hours=6,
                meter_poll_seconds=60,
                afa_rate=0.0,
                calendarific_api_key=Secret(""),
                extra_holidays=(),
                notify_on_failure=True,
                accounts=(),
                maintenance_windows=(),
            )

        app = cast("main.App", NoWindows())
        self.assertEqual(app.next_day_sync(at("2026-12-16 08:00")), at("2026-12-17 00:00"))

    def test_duration_text(self) -> None:
        self.assertEqual(main._duration(30 * 60), "30 min")
        self.assertEqual(main._duration(2 * HOUR), "2 h")
        self.assertEqual(main._duration(timedelta(hours=7, minutes=30).total_seconds()), "7 h 30 min")


if __name__ == "__main__":
    unittest.main()
