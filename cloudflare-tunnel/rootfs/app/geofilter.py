"""Let only the chosen countries through to Home Assistant.

Cloudflare adds ``CF-IPCountry`` (the visitor's ISO 3166 country, ``XX`` when
unknown, ``T1`` for Tor) to every request it forwards through the tunnel and
overwrites any value the visitor sends. This module is a small reverse proxy
that listens on the loopback interface only, so just ``cloudflared`` can reach
it, and checks that header before anything is passed on:

* the country is in the block list: refused;
* there is an allow list and the country is not in it (this includes ``XX``,
  ``T1`` and a missing header): refused;
* otherwise the request goes to Home Assistant (or SSL Cert Manager's proxy),
  with the same certificate checks the tunnel would have used.

A refused request gets ``403``. The app's own public-URL check is answered with
``401`` instead (nothing is proxied), because Home Assistant's host may be in a
country that is not allowed and the check must not call that a broken tunnel.

Connections are kept alive, because opening a new (TLS) connection to Home
Assistant for every request made pages slow: the filter keeps one upstream
connection per visitor connection and reuses it. Every request is still judged
by its own header. Messages are framed (``Content-Length`` / chunked) so one
connection can carry many of them. WebSocket upgrades are passed through and
then piped byte for byte.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import ssl
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import reach
from origin_tls import Origin

_LOGGER = logging.getLogger(__name__)

HOST = "127.0.0.1"
PORT = 36501
URL = f"http://{HOST}:{PORT}"
MAX_HEAD_BYTES = 64 * 1024
HEAD_TIMEOUT_SECONDS = 30
IDLE_TIMEOUT_SECONDS = 120  # a kept-alive visitor connection may wait this long for its next request
UPSTREAM_IDLE_SECONDS = 60  # an idle upstream connection is replaced after this (Home Assistant closes them at 75 s)
POOL_MAX = 16  # idle upstream connections kept ready for any visitor
CONNECT_TIMEOUT_SECONDS = 10
CHUNK_BYTES = 64 * 1024
START_TIMEOUT_SECONDS = 5
COUNTRY_HEADER = b"cf-ipcountry"
_HOP_HEADERS = (b"connection", b"proxy-connection", b"keep-alive", b"expect")
_NO_BODY_STATUS = frozenset({204, 304})


def allowed(country: str | None, allow: frozenset[str], block: frozenset[str]) -> bool:
    """Whether a visitor from ``country`` (an ISO code, as Cloudflare sends it) may pass."""

    code = (country or "").strip().upper()
    if code and code in block:
        return False
    return not allow or code in allow


@dataclass(frozen=True, slots=True)
class Request:
    """The parts of a request head the filter needs."""

    line: bytes
    headers: tuple[tuple[bytes, bytes], ...]
    path: str
    country: str
    agent: str
    upgrade: bool
    method: bytes = b"GET"
    content_length: int | None = None
    chunked: bool = False
    close: bool = False
    expect: bool = False
    bad: bool = False  # unusable framing (a request-smuggling shape): refused with 400


@dataclass(frozen=True, slots=True)
class Framing:
    """How a message body is delimited, read from its headers."""

    content_length: int | None = None
    chunked: bool = False
    close: bool = False
    bad: bool = False


def framing(headers: Iterable[tuple[bytes, bytes]]) -> Framing:
    """Body framing and connection intent from header lines (a message with conflicting framing is ``bad``)."""

    length: int | None = None
    chunked = close = bad = False
    for name, value in headers:
        key = name.lower()
        if key == b"content-length":
            if not value.isdigit() or (length is not None and length != int(value)):
                bad = True
            else:
                length = int(value)
        elif key == b"transfer-encoding":
            if value.lower() == b"chunked":
                chunked = True
            else:
                bad = True
        elif key == b"connection" and b"close" in value.lower():
            close = True
    return Framing(length, chunked, close, bad or (chunked and length is not None))


def parse_head(head: bytes) -> Request | None:
    """Parse a request head (up to the blank line); None when it is not HTTP."""

    lines = head.split(b"\r\n")
    parts = lines[0].split(b" ")
    if len(parts) != 3 or not parts[2].startswith(b"HTTP/"):  # noqa: PLR2004 - method, target, version
        return None
    headers: list[tuple[bytes, bytes]] = []
    for raw in lines[1:]:
        if not raw:
            continue
        name, colon, value = raw.partition(b":")
        if not colon or not name or name != name.strip():
            return None
        headers.append((name, value.strip()))
    country = agent = ""
    upgrade = expect = False
    for name, value in headers:
        key = name.lower()
        if key == COUNTRY_HEADER and not country:
            country = value.decode("ascii", "replace").strip().upper()
        elif key == b"user-agent" and not agent:
            agent = value.decode("latin-1")
        elif key == b"upgrade":
            upgrade = True
        elif key == b"expect" and value.lower() == b"100-continue":
            expect = True
    path = parts[1].decode("latin-1").split("?", 1)[0]
    body = framing(headers)
    return Request(
        lines[0],
        tuple(headers),
        path,
        country,
        agent,
        upgrade,
        parts[0],
        body.content_length,
        body.chunked,
        body.close or parts[2] == b"HTTP/1.0",
        expect,
        body.bad,
    )


def forward_head(request: Request) -> bytes:
    """The head for the upstream: connection headers dropped, ``Upgrade`` or ``close`` kept when the visitor asked."""

    kept = [name + b": " + value for name, value in request.headers if name.lower() not in _HOP_HEADERS]
    if request.upgrade:
        kept.append(b"Connection: Upgrade")
    elif request.close:
        kept.append(b"Connection: close")
    return b"\r\n".join([request.line, *kept]) + b"\r\n\r\n"


def _reply(status: str, text: str) -> bytes:
    body = f"{text}\n".encode()
    head = (
        f"HTTP/1.1 {status}\r\nContent-Type: text/plain; charset=utf-8\r\nContent-Length: {len(body)}\r\n"
        "Cache-Control: no-store\r\nConnection: close\r\n\r\n"
    )
    return head.encode("ascii") + body


@dataclass(frozen=True, slots=True)
class Upstream:
    """Where allowed requests go, and the TLS settings for it."""

    host: str
    port: int
    tls: ssl.SSLContext | None
    server_name: str | None


def _context(origin: Origin) -> ssl.SSLContext | None:
    if not origin.tls:
        return None
    context = ssl.create_default_context()
    if origin.no_tls_verify:
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    elif origin.ca_pool:
        context.load_verify_locations(cafile=origin.ca_pool)
    return context


def build_upstream(origin: Origin) -> Upstream:
    """The connection settings for an origin (raises OSError / ssl.SSLError when its CA file cannot be read)."""

    parts = urlsplit(origin.service)
    host = parts.hostname or ""
    port = parts.port or (443 if origin.tls else 80)
    return Upstream(host, port, _context(origin), origin.server_name)


async def _pipe(source: asyncio.StreamReader, sink: asyncio.StreamWriter, *, half_close: bool) -> None:
    try:
        while data := await source.read(CHUNK_BYTES):
            sink.write(data)
            await sink.drain()
    except (OSError, asyncio.IncompleteReadError):
        return
    finally:
        if half_close:
            with contextlib.suppress(OSError, RuntimeError):
                if sink.can_write_eof():
                    sink.write_eof()


async def _relay_exact(source: asyncio.StreamReader, sink: asyncio.StreamWriter, count: int) -> None:
    while count > 0:
        data = await source.read(min(count, CHUNK_BYTES))
        if not data:
            raise asyncio.IncompleteReadError(b"", count)
        sink.write(data)
        await sink.drain()
        count -= len(data)


async def _relay_chunked(source: asyncio.StreamReader, sink: asyncio.StreamWriter) -> None:
    """Copy a chunked body (and its trailers) as it is, up to and including the last chunk."""

    while True:
        line = await source.readuntil(b"\r\n")
        sink.write(line)
        try:
            size = int(line.split(b";", 1)[0].strip(), 16)
        except ValueError as err:
            raise OSError("bad chunk size") from err
        if size == 0:
            while (trailer := await source.readuntil(b"\r\n")) != b"\r\n":
                sink.write(trailer)
            sink.write(b"\r\n")
            await sink.drain()
            return
        await _relay_exact(source, sink, size + 2)


async def _read_final_head(source: asyncio.StreamReader, sink: asyncio.StreamWriter) -> tuple[bytes, list[bytes], int]:
    """The upstream's final response head ``(raw head, its lines, status)``; interim 1xx heads are passed on."""

    while True:
        head = await source.readuntil(b"\r\n\r\n")
        lines = head[:-4].split(b"\r\n")
        parts = lines[0].split(b" ", 2)
        if len(parts) < 2 or not parts[1].isdigit():  # noqa: PLR2004 - version, status, reason
            raise OSError("the upstream did not answer with HTTP")
        status = int(parts[1])
        if status >= 200 or status == 101:  # noqa: PLR2004 - anything but a 1xx interim (100 Continue...)
            return head, lines, status
        sink.write(head)
        await sink.drain()


class _Retry(Exception):
    """A reused upstream connection turned out to be closed before it answered."""


@dataclass(slots=True)
class _Link:
    """One upstream connection, kept in the pool between requests (any visitor may take it)."""

    reader: asyncio.StreamReader
    writer: asyncio.StreamWriter
    used: float
    upstream: Upstream

    def usable(self, upstream: Upstream) -> bool:
        return (
            self.upstream is upstream
            and not self.reader.at_eof()
            and not self.writer.is_closing()
            and time.monotonic() - self.used < UPSTREAM_IDLE_SECONDS
        )

    async def close(self) -> None:
        self.writer.close()
        with contextlib.suppress(OSError):
            await self.writer.wait_closed()


class GeoFilter:
    """The proxy: start it once, then change the rules and the upstream while it runs."""

    def __init__(self, host: str = HOST, port: int = PORT) -> None:
        self.host = host
        self.port = port
        self._rules: tuple[frozenset[str], frozenset[str]] = (frozenset(), frozenset())
        self._upstream: Upstream | None = None
        self._upstream_key: tuple[Origin, float] | None = None
        self._lock = threading.Lock()
        self._blocked = 0
        self._last_country = ""
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop: asyncio.Event | None = None
        self._ready = threading.Event()
        self._error: OSError | None = None
        self._pool: list[_Link] = []  # idle upstream connections (event-loop thread only)

    # -- Settings (any thread) ---------------------------------------------------------
    def set_rules(self, allow: Iterable[str], block: Iterable[str]) -> None:
        """Replace the country lists (ISO codes); applies to the next request."""

        self._rules = (frozenset(c.upper() for c in allow), frozenset(c.upper() for c in block))

    @property
    def rules(self) -> tuple[frozenset[str], frozenset[str]]:
        return self._rules

    def set_upstream(self, origin: Origin) -> None:
        """Where allowed requests go; the TLS context is rebuilt only when the origin or its CA file changed."""

        try:
            modified = Path(origin.ca_pool).stat().st_mtime if origin.ca_pool else 0.0
        except OSError:
            modified = -1.0
        key = (origin, modified)
        if key == self._upstream_key:
            return
        try:
            upstream: Upstream | None = build_upstream(origin)
        except (OSError, ssl.SSLError) as err:
            _LOGGER.warning("Country filter: cannot use %s: %s", origin.describe(), err)
            upstream = None
        self._upstream, self._upstream_key = upstream, key

    @property
    def blocked(self) -> int:
        """Requests refused since the filter started."""

        with self._lock:
            return self._blocked

    @property
    def last_country(self) -> str:
        """The country of the last refused request ("" when none)."""

        with self._lock:
            return self._last_country

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    # -- Lifecycle ---------------------------------------------------------------------
    def start(self) -> None:
        """Listen (idempotent); raises OSError when the port is taken."""

        if self.running:
            return
        self._ready.clear()
        self._error = None
        self._thread = threading.Thread(target=self._run, daemon=True, name="geo-filter")
        self._thread.start()
        if not self._ready.wait(START_TIMEOUT_SECONDS):
            raise OSError("the country filter did not start")
        if (error := self._startup_error()) is not None:
            self._thread = None
            raise error
        _LOGGER.info("Country filter listening on %s:%d", self.host, self.port)

    def _startup_error(self) -> OSError | None:
        return self._error

    def stop(self) -> None:
        thread, loop, stop = self._thread, self._loop, self._stop
        if thread is None:
            return
        if loop is not None and stop is not None:
            with contextlib.suppress(RuntimeError):  # the loop already ended
                loop.call_soon_threadsafe(stop.set)
        thread.join(timeout=START_TIMEOUT_SECONDS)
        self._thread = None
        _LOGGER.info("Country filter stopped")

    def _run(self) -> None:
        asyncio.run(self._serve())

    async def _serve(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._stop = asyncio.Event()
        try:
            server = await asyncio.start_server(self._handle, self.host, self.port, limit=MAX_HEAD_BYTES)
        except OSError as err:
            self._error = err
            self._ready.set()
            return
        self.port = int(server.sockets[0].getsockname()[1])
        self._ready.set()
        await self._stop.wait()
        server.close()  # no wait_closed(): open WebSockets must not hold shutdown up
        while self._pool:
            self._pool.pop().writer.close()

    # -- Requests ----------------------------------------------------------------------
    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            await self._serve_one(reader, writer)
        except (OSError, TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError) as err:
            _LOGGER.debug("Country filter: connection ended: %s", err)
        except Exception:
            _LOGGER.exception("Country filter: unexpected error")
        finally:
            writer.close()
            with contextlib.suppress(OSError):
                await writer.wait_closed()

    async def _serve_one(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        timeout = HEAD_TIMEOUT_SECONDS
        while True:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout)
            timeout = IDLE_TIMEOUT_SECONDS
            request = parse_head(head[:-4])
            if request is None or request.bad:
                writer.write(_reply("400 Bad Request", "Bad request"))
                await writer.drain()
                return
            allow, block = self._rules
            if not allowed(request.country, allow, block):
                with self._lock:
                    self._blocked += 1
                    self._last_country = request.country or "?"
                if request.agent == reach.USER_AGENT and request.path == "/api/":
                    writer.write(_reply("401 Unauthorized", "Country filter active"))
                else:
                    writer.write(_reply("403 Forbidden", "Access from your country is not allowed"))
                await writer.drain()
                return
            if not await self._proxy(request, reader, writer):
                return

    async def _connect(self, upstream: Upstream) -> _Link:
        up_reader, up_writer = await asyncio.wait_for(
            asyncio.open_connection(
                upstream.host,
                upstream.port,
                ssl=upstream.tls,
                server_hostname=(upstream.server_name or upstream.host) if upstream.tls else None,
                limit=MAX_HEAD_BYTES,
            ),
            CONNECT_TIMEOUT_SECONDS,
        )
        return _Link(up_reader, up_writer, time.monotonic(), upstream)

    def _take(self, upstream: Upstream) -> _Link | None:
        """The most recently used idle upstream connection that is still good (stale ones are closed)."""

        while self._pool:
            link = self._pool.pop()
            if link.usable(upstream):
                return link
            link.writer.close()
        return None

    def _give_back(self, link: _Link) -> None:
        link.used = time.monotonic()
        if len(self._pool) >= POOL_MAX:
            self._pool.pop(0).writer.close()  # the longest idle one makes room
        self._pool.append(link)

    async def _proxy(self, request: Request, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> bool:
        """Pass one allowed request on; True when the visitor connection can carry another."""

        upstream = self._upstream
        if upstream is None:
            writer.write(_reply("502 Bad Gateway", "Home Assistant is not reachable"))
            await writer.drain()
            return False
        if request.expect:
            writer.write(b"HTTP/1.1 100 Continue\r\n\r\n")
            await writer.drain()
        has_body = request.chunked or bool(request.content_length)
        for attempt in (0, 1):
            link = None if attempt else self._take(upstream)
            reused = link is not None
            if link is None:
                try:
                    link = await self._connect(upstream)
                except (OSError, TimeoutError) as err:
                    _LOGGER.debug("Country filter: upstream %s:%d failed: %s", upstream.host, upstream.port, err)
                    writer.write(_reply("502 Bad Gateway", "Home Assistant is not reachable"))
                    await writer.drain()
                    return False
            try:
                keep = await self._relay(
                    request, reader, writer, link, retryable=reused and not has_body and not attempt
                )
            except _Retry:
                link.writer.close()  # the pooled connection was closed under us: try once on a new one
                continue
            except BaseException:
                link.writer.close()
                raise
            if keep:
                self._give_back(link)
            else:
                link.writer.close()
            return keep
        return False  # unreachable: the second attempt is never retryable

    async def _relay(
        self,
        request: Request,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        link: _Link,
        *,
        retryable: bool,
    ) -> bool:
        """One request and its response over ``link``; True when both connections can carry another."""

        try:
            link.writer.write(forward_head(request))
            await link.writer.drain()
            if request.chunked:
                await _relay_chunked(reader, link.writer)
            elif request.content_length:
                await _relay_exact(reader, link.writer, request.content_length)
            head, lines, status = await _read_final_head(link.reader, writer)
        except (OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError) as err:
            if retryable:
                raise _Retry from err
            _LOGGER.debug("Country filter: upstream failed: %s", err)
            writer.write(_reply("502 Bad Gateway", "Home Assistant is not reachable"))
            await writer.drain()
            return False

        writer.write(head)
        await writer.drain()
        if status == 101:  # noqa: PLR2004 - switching protocols: pipe both ways until either side ends
            to_upstream = asyncio.create_task(_pipe(reader, link.writer, half_close=True))
            try:
                await _pipe(link.reader, writer, half_close=False)
            finally:
                to_upstream.cancel()
            return False
        pairs = [(name, value.strip()) for name, _, value in (raw.partition(b":") for raw in lines[1:])]
        body = framing(pairs)
        keep = not body.close and not request.close
        if request.method == b"HEAD" or status in _NO_BODY_STATUS:
            return keep
        if body.chunked:
            await _relay_chunked(link.reader, writer)
        elif body.content_length is not None:
            await _relay_exact(link.reader, writer, body.content_length)
        else:  # delimited by the upstream closing
            await _pipe(link.reader, writer, half_close=False)
            return False
        await writer.drain()
        return keep
