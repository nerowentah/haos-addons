"""Polite outbound HTTP: robots.txt, per-host spacing, a run budget, Retry-After, and honest failures.

Nothing here tries to get past a site's defences. A path that robots.txt
disallows, a bot-protection wall or a rate limit is reported as such (and the
caller tries the next allowed method or shows it in the panel); the User-Agent
is the app's own plain name.
"""

from __future__ import annotations

import email.utils
import logging
import threading
import time
import urllib.error
import urllib.robotparser
from collections.abc import Callable
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import safehttp

_LOGGER = logging.getLogger(__name__)

USER_AGENT = "GroceryPriceTracker/0.1 (Home Assistant app)"
MIN_GAP_SECONDS = 60.0  # one request per host (store) per minute; Shopify answers 429 to much faster
ROBOTS_TTL_SECONDS = 24 * 3600
MAX_PAGE_BYTES = 6 * 1024 * 1024
DEFAULT_RETRY_AFTER = 15 * 60
MAX_RETRY_AFTER = 24 * 3600
HTTP_TOO_MANY = 429
HTTP_UNAVAILABLE = 503
HTTP_FORBIDDEN = 403
HTTP_UNAUTHORIZED = 401
HTTP_NOT_FOUND = 404
HTTP_GONE = 410
HTTP_SERVER_ERROR = 500
BOT_WALLS = (
    (b"captcha-delivery.com", "DataDome bot protection"),
    (b"_Incapsula_Resource", "Imperva bot protection"),
    (b"cf-chl-", "Cloudflare challenge"),
    (b"challenges.cloudflare.com", "Cloudflare challenge"),
    (b"px-captcha", "PerimeterX bot protection"),
)

type Headers = dict[str, str]
# (method, url, headers, body, timeout) -> (status, headers, body); raises OSError when unreachable
type Transport = Callable[[str, str, Headers, bytes | None, float], tuple[int, Headers, bytes]]


class NetError(OSError):
    """A request that did not give a usable answer; ``kind`` says why (shown in the panel)."""

    kind = "down"

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class Blocked(NetError):
    """robots.txt disallows it, or the site answered with a bot-protection wall."""

    kind = "blocked"


class RateLimited(NetError):
    """The site asked us to slow down (429 / 503 with Retry-After)."""

    kind = "rate_limited"

    def __init__(self, message: str, retry_after: float) -> None:
        super().__init__(message, status=HTTP_TOO_MANY)
        self.retry_after = retry_after


class Gone(NetError):
    """The page no longer exists (404 / 410)."""

    kind = "gone"


class BudgetSpent(NetError):
    """This run already made as many requests as it may."""

    kind = "budget"


class Stopping(BudgetSpent):
    """The app is stopping: like a spent budget, nothing is known about the page, so nothing is recorded."""


@dataclass(slots=True)
class Response:
    status: int
    body: bytes
    headers: Headers
    url: str

    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")


def _transport(
    method: str, url: str, headers: Headers, body: bytes | None, timeout: float
) -> tuple[int, Headers, bytes]:
    try:
        with safehttp.open_url(url, method=method, headers=headers, body=body, timeout=timeout) as answer:
            return (
                int(answer.status),
                {k.lower(): v for k, v in answer.headers.items()},
                safehttp.read_limited(answer, MAX_PAGE_BYTES),
            )
    except urllib.error.HTTPError as err:
        try:
            data = safehttp.read_limited(err, 256 * 1024)
        except OSError:
            data = b""
        finally:
            err.close()
        return int(err.code), {k.lower(): v for k, v in (err.headers or {}).items()}, data


def retry_after_seconds(value: str | None, now: float | None = None, default: float = DEFAULT_RETRY_AFTER) -> float:
    """Seconds from a Retry-After header (seconds or an HTTP date), bounded."""

    if not value:
        return default
    text = value.strip()
    if text.isdigit():
        return float(min(max(int(text), 1), MAX_RETRY_AFTER))
    try:
        moment = email.utils.parsedate_to_datetime(text).timestamp()
    except (TypeError, ValueError):
        return default
    return float(min(max(moment - (now if now is not None else time.time()), 1.0), MAX_RETRY_AFTER))


def bot_wall(status: int, body: bytes) -> str:
    """The name of the bot protection a refused answer comes from ("" when it is not one)."""

    if status not in {HTTP_FORBIDDEN, HTTP_UNAUTHORIZED, HTTP_UNAVAILABLE, HTTP_TOO_MANY, 200}:
        return ""
    head = body[:20000]
    for marker, name in BOT_WALLS:
        if marker in head:
            return name
    return ""


@dataclass(slots=True)
class _Robots:
    parser: urllib.robotparser.RobotFileParser | None  # None: everything allowed (no robots.txt)
    deny_all: bool
    fetched: float


@dataclass
class Polite:
    """One shared client for every vendor (thread-safe)."""

    transport: Transport = _transport
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep
    min_gap: float = MIN_GAP_SECONDS
    user_agent: str = USER_AGENT
    timeout: float = 30.0
    stop: threading.Event | None = None  # set while the app stops: a pending wait ends at once
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _last: dict[str, float] = field(default_factory=dict, repr=False)
    _cooldown: dict[str, float] = field(default_factory=dict, repr=False)
    retry_defaults: dict[str, float] = field(default_factory=dict, repr=False)  # host -> wait when a 429 names none
    _robots: dict[str, _Robots] = field(default_factory=dict, repr=False)
    _budget: int | None = field(default=None, repr=False)
    requests: int = 0

    # -- run budget ------------------------------------------------------------------------------
    def start_run(self, budget: int | None) -> None:
        """Limit the requests until the next ``start_run`` (None: no limit)."""

        with self._lock:
            self._budget = budget

    def _spend(self) -> None:
        with self._lock:
            if self._budget is not None:
                if self._budget <= 0:
                    raise BudgetSpent("This run's request budget is used up; the rest waits for the next run")
                self._budget -= 1
            self.requests += 1

    # -- spacing ---------------------------------------------------------------------------------
    def cooldown_left(self, host: str) -> float:
        with self._lock:
            return max(self._cooldown.get(host, 0.0) - self.clock(), 0.0)

    def wait_turn(self, host: str) -> None:
        """Sleep until this host may be asked again (raises RateLimited while it asked us to wait)."""

        left = self.cooldown_left(host)
        if left > 0:
            raise RateLimited(f"{host} asked to slow down; trying again in {int(left // 60) + 1} min", left)
        with self._lock:
            wait = self._last.get(host, -1e12) + self.min_gap - self.clock()
            self._last[host] = self.clock() + max(wait, 0.0)
        if wait > 0:
            if self.stop is None:
                self.sleep(wait)
            elif self.stop.wait(wait):
                raise Stopping("The app is stopping")
        if self.stop is not None and self.stop.is_set():
            raise Stopping("The app is stopping")

    def pause(self, seconds: float) -> None:
        """Wait ``seconds`` (a pending wait ends at once when the app stops, with NetError)."""

        if self.stop is None:
            self.sleep(seconds)
        elif self.stop.wait(seconds):
            raise Stopping("The app is stopping")

    def _rate_limited(self, host: str, seconds: float, path: str) -> RateLimited:
        with self._lock:
            self._cooldown[host] = self.clock() + seconds
        return RateLimited(
            f"{host} asked to slow down (HTTP 429 on {path}); trying again in {int(seconds // 60) + 1} min", seconds
        )

    # -- robots.txt --------------------------------------------------------------------------------
    def _robots_for(self, scheme_host: str) -> _Robots:
        with self._lock:
            cached = self._robots.get(scheme_host)
        if cached is not None and self.clock() - cached.fetched < ROBOTS_TTL_SECONDS:
            return cached
        host = urlsplit(scheme_host).hostname or ""
        self.wait_turn(host)
        self._spend()
        try:
            status, _headers, body = self.transport(
                "GET", f"{scheme_host}/robots.txt", {"User-Agent": self.user_agent}, None, self.timeout
            )
        except (OSError, ValueError) as err:
            raise NetError(f"robots.txt of {host} could not be read: {err}") from err
        if status in {HTTP_UNAUTHORIZED, HTTP_FORBIDDEN}:
            entry = _Robots(None, True, self.clock())
        elif status >= HTTP_SERVER_ERROR:
            raise NetError(f"robots.txt of {host} answered HTTP {status}", status=status)
        elif status >= 400 or not body.strip() or body.lstrip()[:1] == b"<":  # missing (or an HTML page): no rules  # noqa: PLR2004
            entry = _Robots(None, False, self.clock())
        else:
            parser = urllib.robotparser.RobotFileParser()
            parser.parse(body.decode("utf-8", errors="replace").splitlines())
            entry = _Robots(parser, False, self.clock())
        with self._lock:
            self._robots[scheme_host] = entry
        return entry

    def allowed(self, url: str) -> bool:
        """Whether robots.txt lets this app fetch ``url`` (raises NetError when robots.txt is unreachable)."""

        parts = urlsplit(url)
        rules = self._robots_for(f"{parts.scheme}://{parts.netloc}")
        if rules.deny_all:
            return False
        return rules.parser is None or rules.parser.can_fetch(self.user_agent, url)

    # -- requests ---------------------------------------------------------------------------------
    def request(  # noqa: PLR0913 - the parts of a request
        self,
        url: str,
        *,
        method: str = "GET",
        accept: str = "text/html,application/json;q=0.9,*/*;q=0.5",
        headers: Headers | None = None,
        body: bytes | None = None,
        check_robots: bool = True,
    ) -> Response:
        """A successful (2xx) answer, or a NetError subclass saying exactly why not."""

        safehttp.require_https(url)
        host = urlsplit(url).hostname or ""
        if check_robots and not self.allowed(url):
            raise Blocked(f"robots.txt of {host} does not allow {urlsplit(url).path or '/'}")
        self.wait_turn(host)
        self._spend()
        sent = {"User-Agent": self.user_agent, "Accept": accept, **(headers or {})}
        try:
            status, answer_headers, data = self.transport(method, url, sent, body, self.timeout)
        except safehttp.TooLargeError as err:
            raise NetError(str(err)) from err
        except (OSError, ValueError) as err:
            raise NetError(f"{host} could not be reached: {err}") from err
        wall = bot_wall(status, data)
        if (wall and status != 200) or (wall and len(data) < 4096):  # noqa: PLR2004 - a wall page is small
            raise Blocked(f"{host} answered with {wall}; this app does not try to get past it", status=status)
        if status == HTTP_TOO_MANY or (status == HTTP_UNAVAILABLE and "retry-after" in answer_headers):
            raise self._rate_limited(
                host,
                retry_after_seconds(
                    answer_headers.get("retry-after"), default=self.retry_defaults.get(host, DEFAULT_RETRY_AFTER)
                ),
                urlsplit(url).path or "/",
            )
        if status in {HTTP_NOT_FOUND, HTTP_GONE}:
            raise Gone(f"{host} says the page does not exist (HTTP {status})", status=status)
        if status in {HTTP_FORBIDDEN, HTTP_UNAUTHORIZED}:
            raise Blocked(f"{host} refused the request (HTTP {status})", status=status)
        if status >= 400:  # noqa: PLR2004
            raise NetError(f"{host} answered HTTP {status}", status=status)
        return Response(status, data, answer_headers, url)
