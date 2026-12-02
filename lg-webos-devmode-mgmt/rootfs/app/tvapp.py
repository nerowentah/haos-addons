"""Read the Developer Mode session from the DevMode Companion app on an LG webOS TV.

The companion (https://github.com/nerowentah/webos-addons, ``DevMode-Companion``)
answers a small HTTP protocol on the TV's LAN address, so no SSH key, key server or
passphrase is needed. This module is the client for that protocol (PROTOCOL.md).
"""

from __future__ import annotations

import json
import logging
import re
import urllib.error
import urllib.request
from dataclasses import dataclass

import redact
import tvssh

DEFAULT_PORT = 9981
TIMEOUT = 3
MAX_RESPONSE_BYTES = 16 * 1024
SECRET_RE = re.compile(r"^[A-HJ-NP-Z2-9]{12}$")  # the companion's pairing secret, without dashes
SECRET_HELP = "the 12-character code the DevMode Companion app shows, without dashes"  # noqa: S105 - help text

_LOGGER = logging.getLogger(__name__)


class AppError(Exception):
    """The companion app could not be used."""


class AppUnreachableError(AppError):
    """No answer: the TV is off or asleep, the app is not running, or the port is wrong."""


class AppAuthError(AppError):
    """The app refused the secret, or is locked after too many wrong ones."""


class AppNoTokenError(AppError):
    """The app answered but the TV has no session token: Developer Mode is off."""


class AppTokenUnavailableError(AppError):
    """The app cannot read the token on this TV (an unrooted TV may forbid it)."""


class AppProtocolError(AppError):
    """The answer is not what the protocol describes."""


@dataclass(frozen=True, slots=True)
class App:
    """Where and how to reach one TV's companion app."""

    host: redact.Secret
    port: int
    secret: redact.Secret


@dataclass(frozen=True, slots=True)
class AppStats:
    """What ``GET /v1/stats`` reports (None: the TV did not tell)."""

    mode: str
    webos: str | None
    devmode: bool | None
    remain_hours: float | None
    token_present: bool
    uptime_s: int | None
    rss_kb: int | None
    last_error: str | None
    token_reads: int | None = None  # how many times the app handed out the token since it started
    last_token_read_s: int | None = None  # seconds since the last time


def valid_secret(text: str) -> bool:
    """Whether ``text`` looks like a companion pairing secret."""

    return SECRET_RE.match(text) is not None


def normalize_secret(text: str) -> str:
    """The secret as the TV shows it (``ABCD-EFGH-JKLM``) or without dashes, upper-cased and spaces dropped."""

    return text.replace("-", "").replace(" ", "").strip().upper()


def _url(app: App, path: str) -> str:
    host = app.host.reveal()
    bracketed = f"[{host}]" if ":" in host else host
    return f"http://{bracketed}:{app.port}{path}"


def _get(app: App, path: str, *, authorized: bool = False) -> tuple[int, dict[str, object]]:
    """GET ``path``: the status and the JSON object answered (raises AppError)."""

    request = urllib.request.Request(_url(app, path))  # noqa: S310 - http:// by construction, a LAN address
    if authorized:
        request.add_header("Authorization", f"Bearer {app.secret.reveal()}")
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:  # noqa: S310
            status, raw = response.status, response.read(MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as err:
        with err:  # an HTTPError holds the response open
            status, raw = err.code, err.read(MAX_RESPONSE_BYTES + 1)
    except (urllib.error.URLError, OSError, ValueError) as err:
        raise AppUnreachableError("no answer from the companion app") from err
    if len(raw) > MAX_RESPONSE_BYTES:
        raise AppProtocolError("the companion app's answer is too large")
    try:
        payload = json.loads(raw)
    except ValueError as err:
        raise AppProtocolError("the companion app's answer is not JSON") from err
    if not isinstance(payload, dict):
        raise AppProtocolError("the companion app's answer is not an object")
    return status, payload


def _number(value: object) -> float | None:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def _text(value: object) -> str | None:
    return value if isinstance(value, str) else None


def read_stats(app: App) -> AppStats:
    """``GET /v1/stats`` (raises AppError)."""

    status, payload = _get(app, "/v1/stats")
    if status != 200 or payload.get("v") != 1:  # noqa: PLR2004 - HTTP OK; protocol version 1
        raise AppProtocolError("the companion app speaks another protocol version")
    devmode = payload.get("devmode")
    uptime = _number(payload.get("uptime_s"))
    rss = _number(payload.get("rss_kb"))
    return AppStats(
        mode=_text(payload.get("mode")) or "unknown",
        webos=_text(payload.get("webos")),
        devmode=devmode if isinstance(devmode, bool) else None,
        remain_hours=_number(payload.get("remain_hours")),
        token_present=payload.get("token_present") is True,
        uptime_s=int(uptime) if uptime is not None else None,
        rss_kb=int(rss) if rss is not None else None,
        last_error=_text(payload.get("last_error")),
        token_reads=int(reads) if (reads := _number(payload.get("token_reads"))) is not None else None,
        last_token_read_s=int(ago) if (ago := _number(payload.get("last_token_read_s"))) is not None else None,
    )


def ping(app: App) -> None:
    """``GET /v1/ping``: tell the app that Home Assistant is here (raises AppError). Reads no token."""

    status, payload = _get(app, "/v1/ping", authorized=True)
    if status == 200 and payload.get("ok") is True:  # noqa: PLR2004
        return
    if status in (401, 429):
        raise AppAuthError("the companion app refused the secret" if status == 401 else "the companion app is locked")  # noqa: PLR2004
    raise AppProtocolError(f"unexpected answer {status} from the companion app")


def read_token(app: App) -> str:
    """The session token the TV holds right now (raises AppError)."""

    status, payload = _get(app, "/v1/token", authorized=True)
    error = _text(payload.get("error"))
    if status == 200:  # noqa: PLR2004
        token = _text(payload.get("token")) or ""
        if not tvssh.TOKEN_RE.match(token):
            raise AppProtocolError("the companion app returned something that is not a token")
        redact.register(token)
        return token
    if status in (401, 429):
        raise AppAuthError("the companion app refused the secret" if status == 401 else "the companion app is locked")  # noqa: PLR2004
    if status == 404 and error == "no_token":  # noqa: PLR2004
        raise AppNoTokenError("the TV has no Developer Mode session token")
    if status == 404 and error == "token_unavailable":  # noqa: PLR2004
        raise AppTokenUnavailableError("the companion app cannot read the token on this TV")
    raise AppProtocolError(f"unexpected answer {status} from the companion app")
