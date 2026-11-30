"""Test seams: a transport that answers from memory, a Supervisor stand-in and fixtures (placeholder data only)."""

from __future__ import annotations

import copy
import datetime as dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "rootfs" / "app"))

import net
import supervisor
from db import Database

FIXTURES = Path(__file__).resolve().parent / "fixtures"
NOW = dt.datetime(2026, 3, 10, 4, 0, tzinfo=dt.UTC)
STORED: dict[str, object] = {
    "postcode_my": "50000",
    "postcode_sg": "",
    "price_parse_days": 7,
    "validity_check_hour": 4,
    "pricecatcher": True,
    "pricecatcher_hour": 13,
    "history_days": 180,
    "db_location": "data",
    "notify_on_failure": True,
    "notify_on_price_drop": True,
    "log_level": "info",
}

type Answer = tuple[int, dict[str, str], bytes]


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


class FakeTransport:
    """Answers by URL (exact first, then the longest matching prefix); records every request."""

    def __init__(self, answers: dict[str, Answer] | None = None) -> None:
        self.answers: dict[str, Answer] = dict(answers or {})
        self.calls: list[tuple[str, str, dict[str, str]]] = []

    def add(self, url: str, body: str | bytes, status: int = 200, headers: dict[str, str] | None = None) -> None:
        self.answers[url] = (status, headers or {}, body.encode("utf-8") if isinstance(body, str) else body)

    def __call__(
        self, method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float
    ) -> tuple[int, dict[str, str], bytes]:
        del body, timeout
        self.calls.append((method, url, headers))
        if url in self.answers:
            return self.answers[url]
        if url.endswith("/robots.txt"):
            return 404, {}, b""
        matches = [key for key in self.answers if url.startswith(key)]
        if matches:
            return self.answers[max(matches, key=len)]
        raise OSError(f"no fake answer for {url}")

    def urls(self) -> list[str]:
        return [url for _method, url, _headers in self.calls]


class Clock:
    """A monotonic clock the tests move by hand; sleeping moves it too."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def polite(transport: FakeTransport, clock: Clock | None = None) -> net.Polite:
    tick = clock or Clock()
    return net.Polite(transport=transport, clock=tick, sleep=tick.sleep)


def memory_db() -> Database:
    return Database(":memory:")


class FakeSupervisor(supervisor.Supervisor):
    """Options and notifications from memory."""

    def __init__(self) -> None:
        super().__init__("placeholder-token")
        self.stored = copy.deepcopy(STORED)
        self.written: list[dict[str, object]] = []
        self.sent: list[tuple[str, str]] = []

    def _request(self, url: str, method: str = "GET", body: object | None = None, timeout: float = 10.0) -> object:
        del body, timeout
        raise supervisor.SupervisorError(f"HTTP 404 from {method} {url}")

    def fetch_options(self) -> dict[str, object]:
        return copy.deepcopy(self.stored)

    def write_options(self, options: dict[str, object]) -> None:
        self.written.append(copy.deepcopy(options))
        self.stored = copy.deepcopy(options)

    def discover_mobile_targets(self) -> list[str] | None:
        return ["mobile_app_example_phone"]

    def notify(self, targets: list[str], title: str, message: str, notification_id: str) -> None:
        del targets, notification_id
        self.sent.append((title, message))
