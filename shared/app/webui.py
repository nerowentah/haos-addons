"""Ingress web panel server (stdlib only, shared verbatim by every app in this repo).

Edit this file in ``shared/app`` only, then run ``python tools/sync_shared.py``.

The page in ``web/`` is generic: it renders whatever view model ``get_state``
returns (sections -> cards -> stats / toggles / links / notice / actions) and
posts changes back:

* ``GET  api/state``              -> ``get_state()``, tagged in the ``X-Panel-State`` header; with
  ``?known=<tag>`` of the state the page already shows, just ``{"unchanged": true}``
* ``POST api/toggle``  {id, value} -> ``on_toggle(id, value)``
* ``POST api/action``  {id, args}  -> ``on_action(id, args)``
* ``GET  api/options?source=&q=``  -> ``on_options(source, q)`` (typeahead for ``search`` form fields;
  optional: an app without ``panel_options`` answers an empty list)

Cards, sections, toggles, links and actions accept an optional ``icon`` (an
``mdi:`` name); ``web/icons.js`` holds the SVG paths of the names in use.

An action with ``upload`` opens the browser's file picker first and sends the
chosen text files as ``args["files"]`` (read them with :func:`uploaded_files`).
An action with ``form`` (a list of :func:`field`) opens a dialog first and sends
the values as flat ``args`` (read them with the :class:`PanelArgs` checks).
A card may carry a ``table`` (:func:`table`, rows with their own actions); ``wide`` makes it span the row.

Only the Supervisor ingress proxy (172.30.32.2) may connect; Home Assistant has
already authenticated the user (and ``panel_admin`` limits it to admins).

Defence in depth on top of that:

* a change (POST) must be JSON, carry the ``X-Panel-Request`` header the page
  adds and, when the browser says where it came from (``Sec-Fetch-Site``), come
  from the panel's own origin - so another web site cannot make the signed-in
  browser press a button (CSRF);
* every answer has a Content-Security-Policy that only allows the panel's own
  files, and may only be framed by Home Assistant itself;
* connections time out, and the size of a request is checked before it is read.
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import json
import logging
import math
import re
import threading
from collections.abc import Callable, Collection, Mapping, Sequence
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from socketserver import TCPServer
from typing import Protocol
from urllib.parse import parse_qs, urlsplit

_LOGGER = logging.getLogger(__name__)

INGRESS_PORT = 8099
ALLOWED_CLIENTS = frozenset({"172.30.32.2", "127.0.0.1", "::1"})
MAX_BODY_BYTES = 1024 * 1024  # room for a few uploaded text files
MAX_UPLOAD_FILES = 8
MAX_UPLOAD_BYTES = 64 * 1024  # per file; the page checks this before sending
MAX_TEXT_CHARS = 2000  # a line typed into a prompt
MAX_URL_CHARS = 2000
MAX_QUERY_CHARS = 100  # what a typeahead sends
MAX_OPTIONS = 50  # what a typeahead shows
MAX_IDS = 500
FIELD_KINDS = frozenset({"text", "number", "select", "search", "checkbox", "textarea", "date", "url"})
_SOURCE_NAME = re.compile(r"[a-z0-9_.:-]{1,64}")
REQUEST_TIMEOUT_SECONDS = 15  # a client that stops sending is dropped
STATIC_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
}

# The page's own fetch() adds this header. A form on another site cannot, and a
# script on another site would need a CORS preflight, which is never answered.
REQUEST_HEADER = "X-Panel-Request"
STATE_HEADER = "X-Panel-State"  # names the state sent, so the next poll can ask for changes only
SAME_ORIGIN_SITES = frozenset({"same-origin", "none"})  # Sec-Fetch-Site values of the panel itself
CONTENT_SECURITY_POLICY = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'self'"
)
SECURITY_HEADERS = (
    ("Cache-Control", "no-store"),
    ("X-Content-Type-Options", "nosniff"),
    ("Content-Security-Policy", CONTENT_SECURITY_POLICY),
    ("X-Frame-Options", "SAMEORIGIN"),
    ("Referrer-Policy", "no-referrer"),
    ("Cross-Origin-Resource-Policy", "same-origin"),
)

StateGetter = Callable[[], dict[str, object]]
ToggleHandler = Callable[[str, bool], None]
ActionHandler = Callable[[str, "PanelArgs"], str | None]
OptionsHandler = Callable[[str, str], list[dict[str, str]]]


class PanelError(ValueError):
    """A user-facing error returned to the panel as HTTP 400."""


class _RejectedError(Exception):
    """A request that is refused before it reaches the app (status, message for the page)."""

    def __init__(self, status: HTTPStatus, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


class PanelArgs(dict[str, object]):
    """The ``args`` of an action, as sent by the page: untrusted, so read them through these checks.

    It is still a ``dict``; the methods raise :class:`PanelError` (shown to the
    user) when a value is missing or is not what the action expects.
    """

    def text(self, key: str = "text", *, max_len: int = MAX_TEXT_CHARS, required: bool = False) -> str:
        """A line of text: stripped, without control characters, at most ``max_len`` characters."""

        value = self.get(key)
        if value is None:
            value = ""
        if not isinstance(value, str):
            raise PanelError(f"{key} must be text")
        text = value.strip()
        if len(text) > max_len:
            raise PanelError(f"{key} is longer than {max_len} characters")
        if any(not char.isprintable() for char in text):
            raise PanelError(f"{key} must be a single line of text")
        if required and not text:
            raise PanelError(f"{key} is required")
        return text

    def multiline(self, key: str, *, max_len: int = MAX_TEXT_CHARS, required: bool = False) -> str:
        """Text from a ``textarea``: like :meth:`text`, but line breaks and tabs are kept."""

        value = self.get(key)
        if value is None:
            value = ""
        if not isinstance(value, str):
            raise PanelError(f"{key} must be text")
        text = value.replace("\r\n", "\n").replace("\r", "\n").strip()
        if len(text) > max_len:
            raise PanelError(f"{key} is longer than {max_len} characters")
        if any(not (char.isprintable() or char in "\n\t") for char in text):
            raise PanelError(f"{key} contains control characters")
        if required and not text:
            raise PanelError(f"{key} is required")
        return text

    def lines(self, key: str, *, max_lines: int = 100, max_len: int = MAX_TEXT_CHARS) -> list[str]:
        """The non-empty lines of a ``textarea`` (stripped), at most ``max_lines`` of them."""

        text = self.multiline(key, max_len=max_lines * (max_len + 1))
        rows = [line.strip() for line in text.split("\n") if line.strip()]
        if len(rows) > max_lines:
            raise PanelError(f"{key}: at most {max_lines} lines")
        if any(len(line) > max_len for line in rows):
            raise PanelError(f"{key}: a line is longer than {max_len} characters")
        return rows

    def ident(self, key: str, pattern: re.Pattern[str] | None = None, *, max_len: int = 200) -> str:
        """An identifier the page echoes back (an account, a device, a key): required, and matching ``pattern``."""

        text = self.text(key, max_len=max_len, required=True)
        if pattern is not None and not pattern.fullmatch(text):
            raise PanelError(f"{key} is not valid")
        return text

    def flag(self, key: str, *, default: bool | None = None) -> bool:
        """A true/false value (``default`` when the page did not send it)."""

        value = self.get(key)
        if value is None and default is not None:
            return default
        if not isinstance(value, bool):
            raise PanelError(f"{key} must be true or false")
        return value

    def number(
        self,
        key: str,
        *,
        minimum: float | None = None,
        maximum: float | None = None,
        required: bool = False,
        integer: bool = False,
    ) -> float | None:
        """A number from a ``number`` field (None when left empty and not ``required``)."""

        value = self.get(key)
        if isinstance(value, str):
            value = value.strip()
            if value:
                try:
                    value = float(value)
                except ValueError:
                    raise PanelError(f"{key} must be a number") from None
        if value is None or value == "":
            if required:
                raise PanelError(f"{key} is required")
            return None
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise PanelError(f"{key} must be a number")
        number = float(value)
        if not math.isfinite(number):
            raise PanelError(f"{key} must be a number")
        if integer and not number.is_integer():
            raise PanelError(f"{key} must be a whole number")
        if minimum is not None and number < minimum:
            raise PanelError(f"{key} must be at least {minimum:g}")
        if maximum is not None and number > maximum:
            raise PanelError(f"{key} must be at most {maximum:g}")
        return number

    def choice(self, key: str, allowed: Collection[str], *, default: str | None = None) -> str:
        """One of ``allowed`` (from a ``select`` field); ``default`` when the page sent nothing."""

        text = self.text(key, max_len=200)
        if not text and default is not None:
            return default
        if text not in allowed:
            raise PanelError(f"{key} is not one of the choices")
        return text

    def ids(self, key: str, *, max_items: int = MAX_IDS) -> list[str]:
        """A list of short identifiers (each a single line of at most 200 characters)."""

        value = self.get(key)
        if value is None:
            return []
        if not isinstance(value, list) or len(value) > max_items:
            raise PanelError(f"{key} must be a list of at most {max_items} entries")
        out: list[str] = []
        for item in value:
            if not isinstance(item, str | int) or isinstance(item, bool):
                raise PanelError(f"{key} must be a list of identifiers")
            text = str(item).strip()
            if not text or len(text) > 200 or any(not char.isprintable() for char in text):  # noqa: PLR2004 - id length
                raise PanelError(f"{key} must be a list of identifiers")
            out.append(text)
        return out

    def url(self, key: str = "url", *, required: bool = True) -> str:
        """An ``https://`` address with a host ("" when left empty and not ``required``)."""

        text = self.text(key, max_len=MAX_URL_CHARS, required=required)
        if not text:
            return ""
        parts = urlsplit(text)
        if parts.scheme.lower() != "https" or not parts.hostname or parts.username or parts.password:
            raise PanelError(f"{key} must be an https:// address")
        if any(char.isspace() for char in text):
            raise PanelError(f"{key} must not contain spaces")
        return text

    def date(self, key: str, *, required: bool = False) -> _dt.date | None:
        """A ``YYYY-MM-DD`` date from a ``date`` field (None when left empty and not ``required``)."""

        text = self.text(key, max_len=10, required=required)
        if not text:
            return None
        try:
            return _dt.date.fromisoformat(text)
        except ValueError:
            raise PanelError(f"{key} must be a date (YYYY-MM-DD)") from None

    def files(self) -> list[tuple[str, str]]:
        """``(name, text)`` of the files an ``upload`` action sent (see :func:`uploaded_files`)."""

        return uploaded_files(self)


class PanelTarget(Protocol):
    """What the router forwards to: the app, or a :class:`SetupView` while the options are invalid."""

    def panel_state(self) -> dict[str, object]:
        """Current view model."""

    def panel_toggle(self, toggle_id: str, value: bool, /) -> None:
        """A switch was flipped."""

    def panel_action(self, action_id: str, args: PanelArgs, /) -> str | None:
        """A button was pressed; the returned text is shown to the user."""


class PanelRouter:
    """Routes panel calls to whatever is active: a SetupView while options are invalid, then the app.

    Each app object provides ``panel_state()``, ``panel_toggle(id, value)`` and ``panel_action(id, args)``.
    """

    def __init__(self, target: PanelTarget | None = None) -> None:
        self.target = target

    def get_state(self) -> dict[str, object]:
        """Current view model."""

        if self.target is None:
            return {"title": "Starting", "subtitle": "Starting up...", "sections": []}
        return self.target.panel_state()

    def on_toggle(self, toggle_id: str, value: bool) -> None:
        """Forward a switch."""

        if self.target is None:
            raise PanelError("Still starting; try again in a moment")
        self.target.panel_toggle(toggle_id, value)

    def on_action(self, action_id: str, args: PanelArgs) -> str | None:
        """Forward a button."""

        if self.target is None:
            raise PanelError("Still starting; try again in a moment")
        return self.target.panel_action(action_id, args)

    def on_options(self, source: str, query: str) -> list[dict[str, str]]:
        """Forward a typeahead query to the target's optional ``panel_options(source, query)``."""

        handler = getattr(self.target, "panel_options", None)
        if handler is None:
            return []
        result = handler(source, query)
        if not isinstance(result, list):
            return []
        return clean_options(result)


class SetupView:
    """Panel shown while the app options are invalid: the app waits instead of crash-looping."""

    def __init__(self, title: str, error: str, how_to_fix: str, example: str = "") -> None:
        self.title = title
        self.error = error
        self.how_to_fix = how_to_fix
        self.example = example

    def panel_state(self) -> dict[str, object]:
        """View model: the problem, how to fix it and an example."""

        cards: list[dict[str, object]] = [
            {
                "title": "Configuration needs attention",
                "icon": "mdi:alert-circle",
                "badge": badge("Waiting", "warn"),
                "notice": notice(self.error, "error"),
                "empty": self.how_to_fix,
            }
        ]
        if self.example:
            cards.append({"title": "Example", "icon": "mdi:file-document-edit", "empty": self.example, "mono": True})
        return {
            "title": self.title,
            "subtitle": "Waiting for a valid configuration",
            "sections": [{"title": "Setup", "icon": "mdi:cog", "cards": cards}],
        }

    def panel_toggle(self, _toggle_id: str, _value: bool) -> None:
        """Nothing to switch yet."""

        raise PanelError("Fix the configuration first")

    def panel_action(self, _action_id: str, _args: PanelArgs) -> str | None:
        """Nothing to run yet."""

        raise PanelError("Fix the configuration first")


SECRET_PREFIX = "!secret "  # noqa: S105 - the reference syntax, not a secret


class SecretError(ValueError):
    """An option names a ``!secret`` whose value this run does not have."""


class SecretRefs:
    """``!secret name`` references in the stored options, with the values the Supervisor resolved.

    The Supervisor resolves ``!secret`` only into /data/options.json, when the
    app starts; its API (``/addons/self/info``) returns the references. Live
    option changes therefore come back as references: resolve them with the
    values from start-up, and write the references (never the values) back.
    """

    def __init__(self) -> None:
        self._values: dict[str, object] = {}

    def __len__(self) -> int:
        return len(self._values)

    def learn(self, stored: object, resolved: object) -> None:
        """Record the resolved value of every reference in ``stored`` (walked in step with ``resolved``)."""

        if isinstance(stored, str):
            if stored.startswith(SECRET_PREFIX) and resolved is not None and resolved != stored:
                self._values[stored[len(SECRET_PREFIX) :].strip()] = resolved
        elif isinstance(stored, dict) and isinstance(resolved, dict):
            for key, value in stored.items():
                self.learn(value, resolved.get(key))
        elif isinstance(stored, list) and isinstance(resolved, list):
            for value, resolved_value in zip(stored, resolved, strict=False):
                self.learn(value, resolved_value)

    def resolve_options(self, raw: dict[str, object]) -> dict[str, object]:
        """A copy of the stored options with every reference replaced by its value (raises SecretError)."""

        return {key: self.resolve(value) for key, value in raw.items()}

    def resolve(self, raw: object) -> object:
        """A copy of ``raw`` with every reference replaced by its value (raises SecretError)."""

        if isinstance(raw, str) and raw.startswith(SECRET_PREFIX):
            name = raw[len(SECRET_PREFIX) :].strip()
            if name not in self._values:
                raise SecretError(
                    f"An option uses !secret {name}, which was added after the app started; restart the app to load it"
                )
            return self._values[name]
        if isinstance(raw, dict):
            return {key: self.resolve(value) for key, value in raw.items()}
        if isinstance(raw, list):
            return [self.resolve(value) for value in raw]
        return raw


def initial_options(
    load_resolved: Callable[[], dict[str, object]],
    fetch_stored: Callable[[], dict[str, object]],
    secrets: SecretRefs,
) -> dict[str, object]:
    """Options to start with: the stored ones (with references) when the Supervisor answers, else the file.

    Teaches ``secrets`` the resolved values from /data/options.json on the way.
    """

    try:
        resolved: dict[str, object] | None = load_resolved()
    except ValueError:
        resolved = None
    try:
        stored: dict[str, object] | None = fetch_stored()
    except (OSError, RuntimeError, ValueError):
        stored = None
    if stored is not None and resolved is not None:
        secrets.learn(stored, resolved)
    if stored is not None:
        return stored
    return resolved or {}


def wait_for_valid_config(
    fetch: Callable[[], dict[str, object]],
    validate: Callable[[dict[str, object]], object],
    view: SetupView,
    stop: threading.Event,
    interval: float = 15.0,
) -> tuple[dict[str, object], object] | None:
    """Poll the saved options until ``validate`` accepts them; None when stopped first."""

    while not stop.wait(interval):
        try:
            raw = fetch()
        except (OSError, RuntimeError, ValueError):
            continue
        try:
            return raw, validate(raw)
        except ValueError as err:
            if str(err) != view.error:
                view.error = str(err)
                _LOGGER.error("Configuration still invalid: %s", err)  # noqa: TRY400 - no traceback needed
    return None


class PanelServer:
    """Serves the panel files and the small JSON API on the ingress port."""

    def __init__(  # noqa: PLR0913 - the panel's callbacks
        self,
        web_dir: Path,
        get_state: StateGetter,
        on_toggle: ToggleHandler,
        on_action: ActionHandler,
        port: int = INGRESS_PORT,
        *,
        on_options: OptionsHandler | None = None,
    ) -> None:
        self.web_dir = web_dir.resolve()
        self.get_state = get_state
        self.on_toggle = on_toggle
        self.on_action = on_action
        self.on_options = on_options
        self.port = port
        self._server: _Server | None = None

    def start(self) -> None:
        """Start serving in a daemon thread."""

        panel = self

        class Handler(_Handler):
            server_panel = panel

        self._server = _Server(("0.0.0.0", self.port), Handler)  # noqa: S104 - ingress proxy reaches the container IP
        self._server.daemon_threads = True
        self.port = int(self._server.server_address[1])
        threading.Thread(target=self._server.serve_forever, name="panel", daemon=True).start()
        _LOGGER.info("Web panel listening on port %d (open it from the Home Assistant sidebar)", self.port)

    def stop(self) -> None:
        """Stop serving."""

        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()


class _Server(ThreadingHTTPServer):
    """Drops a connection from anything but the ingress proxy before a thread is started for it."""

    def server_bind(self) -> None:
        """Bind without HTTPServer's lookup of this host's name: nothing uses it, and it can take seconds."""

        TCPServer.server_bind(self)
        self.server_name, self.server_port = str(self.server_address[0]), int(self.server_address[1])

    def verify_request(self, request: object, client_address: object) -> bool:  # noqa: ARG002 - socketserver's signature
        return isinstance(client_address, tuple) and client_address[0] in ALLOWED_CLIENTS


class _Handler(BaseHTTPRequestHandler):
    server_panel: PanelServer
    server_version = "panel/1"
    sys_version = ""
    timeout = REQUEST_TIMEOUT_SECONDS

    def log_message(self, format: str, *args: object) -> None:
        _LOGGER.debug("panel: " + format, *args)

    def _allowed(self) -> bool:
        if self.client_address[0] in ALLOWED_CLIENTS:
            return True
        self._send_json(HTTPStatus.FORBIDDEN, {"error": "Open this page from the Home Assistant sidebar"})
        return False

    def _send(self, status: HTTPStatus, body: bytes, content_type: str, *, state_tag: str = "") -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for name, value in SECURITY_HEADERS:
            self.send_header(name, value)
        if state_tag:
            self.send_header(STATE_HEADER, state_tag)
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, status: HTTPStatus, payload: object) -> None:
        self._send(status, json.dumps(payload).encode("utf-8"), "application/json; charset=utf-8")

    def do_GET(self) -> None:
        if not self._allowed():
            return
        path = urlsplit(self.path).path
        if path.endswith("/api/state") or path == "api/state":
            self._send_state()
            return
        if path.endswith("/api/options") or path == "api/options":
            self._send_options()
            return

        name = path.rsplit("/", 1)[-1] or "index.html"
        web_dir = self.server_panel.web_dir
        target = (web_dir / name).resolve()
        content_type = STATIC_TYPES.get(target.suffix)
        if target.parent != web_dir or content_type is None or not target.is_file():
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
            return
        self._send(HTTPStatus.OK, target.read_bytes(), content_type)

    def _send_state(self) -> None:
        """Answer a poll: the whole state, or a short note when the page already shows it."""

        try:
            body = json.dumps(self.server_panel.get_state()).encode("utf-8")
        except Exception:
            _LOGGER.exception("Panel state failed")
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "Could not build the panel state"})
            return
        tag = hashlib.sha256(body).hexdigest()
        if f"known={tag}" in urlsplit(self.path).query.split("&"):
            body = b'{"unchanged": true}'
        self._send(HTTPStatus.OK, body, "application/json; charset=utf-8", state_tag=tag)

    def _send_options(self) -> None:
        """Answer a typeahead: ``{"options": [{value, label}, ...]}`` (at most MAX_OPTIONS)."""

        handler = self.server_panel.on_options
        query = parse_qs(urlsplit(self.path).query, max_num_fields=4)
        source = (query.get("source") or [""])[0]
        text = (query.get("q") or [""])[0].strip()
        if handler is None:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
            return
        if not _SOURCE_NAME.fullmatch(source) or len(text) > MAX_QUERY_CHARS or not text.isprintable():
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid request"})
            return
        try:
            options = clean_options(handler(source, text))
        except PanelError as err:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(err)})
            return
        except Exception:
            _LOGGER.exception("Panel options failed")
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "Something went wrong; see the app log"})
            return
        self._send_json(HTTPStatus.OK, {"options": options})

    def do_POST(self) -> None:
        if not self._allowed():
            return
        path = urlsplit(self.path).path
        if not path.endswith(("/api/toggle", "/api/action")):
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
            return
        try:
            status, payload = self._answer(path)
        except TimeoutError:  # the client stopped sending
            self.close_connection = True
            return
        self._send_json(status, payload)

    def _answer(self, path: str) -> tuple[HTTPStatus, dict[str, object]]:
        """Run one change and say what to send back; nothing in a request can make this raise (but a timeout)."""

        try:
            self._check_origin()
            message = self._dispatch(path, self._read_body())
        except _RejectedError as err:
            self.close_connection = True  # the body may not have been read
            return err.status, {"error": err.message}
        except PanelError as err:
            return HTTPStatus.BAD_REQUEST, {"error": str(err)}
        except (ValueError, RecursionError):
            return HTTPStatus.BAD_REQUEST, {"error": "Invalid request"}
        except TimeoutError:
            raise
        except Exception:
            _LOGGER.exception("Panel request failed")
            return HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "Something went wrong; see the app log"}
        return HTTPStatus.OK, {"ok": True, "message": message}

    def _check_origin(self) -> None:
        """Refuse a change that did not come from the panel page itself (CSRF)."""

        content_type = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if content_type != "application/json":
            raise _RejectedError(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "Expected application/json")
        site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
        if self.headers.get(REQUEST_HEADER) != "1" or (site and site not in SAME_ORIGIN_SITES):
            raise _RejectedError(HTTPStatus.FORBIDDEN, "Reload this page and try again")

    def _read_body(self) -> dict[str, object]:
        if self.headers.get("Transfer-Encoding"):
            raise _RejectedError(HTTPStatus.BAD_REQUEST, "Invalid request")
        raw_length = (self.headers.get("Content-Length") or "").strip()
        if not raw_length:
            raise _RejectedError(HTTPStatus.LENGTH_REQUIRED, "Invalid request")
        if not raw_length.isascii() or not raw_length.isdigit():
            raise _RejectedError(HTTPStatus.BAD_REQUEST, "Invalid request")
        length = int(raw_length)
        if length > MAX_BODY_BYTES:
            raise _RejectedError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "Request too large")
        raw = self.rfile.read(length)
        if len(raw) != length:
            raise _RejectedError(HTTPStatus.BAD_REQUEST, "Invalid request")
        body = json.loads(raw or b"{}")
        if not isinstance(body, dict):
            raise PanelError("Expected a JSON object")
        return body

    def _dispatch(self, path: str, body: dict[str, object]) -> str | None:
        if path.endswith("/api/toggle"):
            value = body.get("value")
            if not isinstance(value, bool):
                raise PanelError("value must be true or false")
            self.server_panel.on_toggle(str(body.get("id") or ""), value)
            return None
        args = body.get("args")
        return self.server_panel.on_action(str(body.get("id") or ""), PanelArgs(args if isinstance(args, dict) else {}))


# -- View-model helpers (shared by the apps) -----------------------------------
def toggle(  # noqa: PLR0913 - view-model fields
    toggle_id: str, label: str, value: bool, description: str = "", *, disabled: bool = False, icon: str = ""
) -> dict[str, object]:
    """A switch row (``icon`` is an ``mdi:`` name known to web/icons.js)."""

    return {
        "id": toggle_id,
        "label": label,
        "value": value,
        "description": description,
        "disabled": disabled,
        "icon": icon,
    }


def stat(label: str, value: object, unit: str = "") -> dict[str, object]:
    """A label/value tile ("-" when value is None)."""

    return {"label": label, "value": "-" if value is None or value == "" else str(value), "unit": unit}


HA_PATH_PREFIX = "/config/"


def action(  # noqa: PLR0913 - view-model fields
    action_id: str,
    label: str,
    args: Mapping[str, object] | None = None,
    *,
    disabled: bool = False,
    confirm: str = "",
    danger: bool = False,
    reason: str = "",
    icon: str = "",
    prompt: str = "",
    prompt_value: str = "",
    upload: str = "",
    form: Sequence[Mapping[str, object]] | None = None,
    form_title: str = "",
    submit: str = "",
) -> dict[str, object]:
    """A button; ``confirm`` asks first, ``reason`` explains why it is disabled.

    ``prompt`` asks for a line of text first (pre-filled with ``prompt_value``); it arrives as ``args["text"]``.
    ``upload`` (an ``accept`` list such as ``".pem,.crt"``) asks for text files first; they arrive as
    ``args["files"]`` (see :func:`uploaded_files`). Do not combine it with ``confirm``: browsers only open
    a file picker straight after a click.
    ``form`` (a list of :func:`field`) opens a dialog titled ``form_title`` (button ``submit``) first; the
    values arrive as flat ``args`` next to the fixed ones. Do not combine it with ``prompt`` or ``upload``.
    """

    if form and (prompt or upload):
        raise ValueError("an action with a form cannot also prompt or upload")

    return {
        "id": action_id,
        "label": label,
        "args": dict(args or {}),
        "disabled": disabled,
        "confirm": confirm,
        "danger": danger,
        "reason": reason,
        "icon": icon,
        "prompt": prompt,
        "prompt_value": prompt_value,
        "upload": upload,
        "form": [dict(item) for item in form or ()],
        "form_title": form_title or label,
        "submit": submit or "Save",
    }


def uploaded_files(args: dict[str, object]) -> list[tuple[str, str]]:
    """``(name, text)`` of the files an ``upload`` action sent; raises PanelError when there are none or too many."""

    rows = args.get("files")
    if not isinstance(rows, list) or not rows:
        raise PanelError("Choose a file to upload")
    if len(rows) > MAX_UPLOAD_FILES:
        raise PanelError(f"Choose at most {MAX_UPLOAD_FILES} files")
    files: list[tuple[str, str]] = []
    for item in rows:
        if not isinstance(item, dict) or not isinstance(item.get("text"), str):
            raise PanelError("Invalid upload")
        text = str(item["text"])
        name = str(item.get("name") or "file")[:120]
        if len(text.encode("utf-8")) > MAX_UPLOAD_BYTES:
            raise PanelError(f"{name} is larger than {MAX_UPLOAD_BYTES // 1024} KB")
        files.append((name, text))
    return files


def link(label: str, path: str, description: str = "", *, button: str = "Edit", icon: str = "") -> dict[str, object]:
    """A row (in ``links``) or button (in ``actions``) that opens a Home Assistant page, e.g. an automation."""

    if not path.startswith(HA_PATH_PREFIX):
        raise ValueError(f"panel links must point into {HA_PATH_PREFIX}")
    return {"label": label, "path": path, "description": description, "button": button, "icon": icon}


def external(
    label: str, url: str, description: str = "", *, button: str = "Open", icon: str = "mdi:open-in-new"
) -> dict[str, object]:
    """A row (in ``links``) or button (in ``actions``) that opens an https:// page in a new browser tab."""

    if not url.startswith("https://"):
        raise ValueError("external links must use https://")
    return {"label": label, "url": url, "path": "", "description": description, "button": button, "icon": icon}


def row(label: str, description: str = "", *, icon: str = "") -> dict[str, object]:
    """A plain row (in ``links``) without a button, e.g. a note or a list entry."""

    return {"label": label, "path": "", "description": description, "button": "", "icon": icon}


def notice(text: str, tone: str = "warn") -> dict[str, str]:
    """A highlighted message inside a card; tone is ok | warn | error | neutral."""

    return {"text": text, "tone": tone}


def badge(text: str, tone: str = "neutral") -> dict[str, str]:
    """A status chip; tone is ok | warn | error | neutral | off."""

    return {"text": text, "tone": tone}


def hero_item(label: str, value: object, unit: str = "") -> dict[str, object]:
    """A large headline figure (a card's ``hero`` is a list of these)."""

    return stat(label, value, unit)


def progress(fraction: float, label: str, caption: str = "") -> dict[str, object]:
    """A thin progress bar; ``fraction`` is clamped to 0..1."""

    return {"value": round(min(max(fraction, 0.0), 1.0), 4), "label": label, "caption": caption}


def chart(title: str, bars: list[tuple[str, float]], unit: str = "", caption: str = "") -> dict[str, object] | None:
    """A small bar chart of (label, value) pairs, oldest first; None when there is nothing to draw."""

    if not bars:
        return None
    return {
        "title": title,
        "unit": unit,
        "caption": caption,
        "bars": [{"label": label, "value": round(float(value), 3)} for label, value in bars],
    }


def field(  # noqa: PLR0913 - view-model fields
    key: str,
    label: str,
    kind: str = "text",
    *,
    value: object = None,
    options: Sequence[tuple[str, str]] = (),
    required: bool = False,
    minimum: float | None = None,
    maximum: float | None = None,
    step: float | None = None,
    source: str = "",
    value_label: str = "",
    placeholder: str = "",
    description: str = "",
    free: bool = False,
) -> dict[str, object]:
    """One input of an action's ``form``.

    ``kind``: text | number | select (``options`` = (value, label) pairs) | search (typeahead from
    ``api/options?source=``; ``value``/``value_label`` pre-fill it, ``free`` also accepts typed text) |
    checkbox | textarea | date | url.
    """

    if kind not in FIELD_KINDS:
        raise ValueError(f"unknown field kind {kind!r}")
    if kind == "search" and not _SOURCE_NAME.fullmatch(source):
        raise ValueError("a search field needs a source name")
    return {
        "key": key,
        "label": label,
        "kind": kind,
        "value": value,
        "options": [{"value": str(v), "label": str(text)} for v, text in options],
        "required": required,
        "min": minimum,
        "max": maximum,
        "step": step,
        "source": source,
        "value_label": value_label,
        "placeholder": placeholder,
        "description": description,
        "free": free,
    }


def option(value: object, label: str, description: str = "") -> dict[str, str]:
    """One typeahead suggestion (what ``panel_options`` returns a list of)."""

    return {"value": str(value), "label": label, "description": description}


def clean_options(rows: Sequence[object]) -> list[dict[str, str]]:
    """At most MAX_OPTIONS well-formed ``{value, label, description}`` suggestions."""

    out: list[dict[str, str]] = []
    for row_item in rows:
        if not isinstance(row_item, Mapping):
            continue
        out.append(
            {
                "value": str(row_item.get("value", ""))[:200],
                "label": str(row_item.get("label", ""))[:200],
                "description": str(row_item.get("description", "") or "")[:200],
            }
        )
        if len(out) >= MAX_OPTIONS:
            break
    return out


CELL_FILLS = ("best", "good", "bad")


def column(  # noqa: PLR0913 - view-model fields
    key: str, label: str, *, align: str = "left", sticky: bool = False, fill: str = "", group: str = ""
) -> dict[str, object]:
    """A table column (``align``: left | right | center).

    ``group`` names what the column belongs to (a store): with the table's ``column_filter`` dropdown, picking a
    group shows only that group's columns (and the columns that have no group).

    ``sticky`` columns stay in place while the rest of a wide table scrolls sideways (put them first);
    ``fill="best"`` paints the whole column, header included, as the highlighted one (a price matrix's
    "cheapest" column).
    """

    return {
        "key": key,
        "label": label,
        "align": align if align in {"left", "right", "center"} else "left",
        "sticky": sticky,
        "fill": fill if fill in CELL_FILLS else "",
        "group": group[:60],
    }


def cell(  # noqa: PLR0913 - view-model fields
    text: object,
    *,
    sub: str = "",
    tone: str = "",
    url: str = "",
    strong: bool = False,
    fill: str = "",
    chip: str = "",
    flag: str = "",
) -> dict[str, object]:
    """A rich table cell: a second line (``sub``), a tone (ok | warn | error | off), an https link.

    ``fill`` tints the cell's background (best | good | bad: the cheapest and dearest of a row in a price
    matrix), ``chip`` is a small label under the text (the store) and ``flag`` a tag in the cell's corner.
    """

    if url and not url.startswith("https://"):
        raise ValueError("table links must use https://")
    return {
        "text": "-" if text is None or text == "" else str(text),
        "sub": sub,
        "tone": tone,
        "url": url,
        "strong": strong,
        "fill": fill if fill in CELL_FILLS else "",
        "chip": chip[:40],
        "flag": flag[:12],
    }


def table_row(  # noqa: PLR0913 - view-model fields
    row_id: str,
    cells: Mapping[str, object],
    *,
    actions: Sequence[Mapping[str, object]] = (),
    tone: str = "",
    search: str = "",
    group: str = "",
) -> dict[str, object]:
    """A table row: ``cells`` maps column keys to text or :func:`cell`; ``actions`` are :func:`action` buttons.

    ``search`` is the text a table's search box matches this row on (default: the row's visible text);
    ``group`` is what the table's ``row_filter`` dropdown filters on (a store).
    """

    return {
        "id": row_id,
        "cells": {key: cell(value) if not isinstance(value, Mapping) else dict(value) for key, value in cells.items()},
        "actions": [dict(item) for item in actions],
        "tone": tone,
        "search": search[:500],
        "group": group[:60],
    }


def table(  # noqa: PLR0913 - view-model fields
    columns: Sequence[Mapping[str, object]],
    rows: Sequence[Mapping[str, object]],
    *,
    empty: str = "Nothing here yet",
    title: str = "",
    note: str = "",
    search: str = "",
    search_action: str = "",
    sortable: bool = False,
    column_filter: str = "",
    row_filter: str = "",
) -> dict[str, object]:
    """A table for a card's ``table``: scrolls sideways on narrow screens, ``empty`` shows when there are no rows,
    ``note`` is a small line under it (such as when the figures were last updated).

    ``search`` (its placeholder text) adds a box that filters the rows as you type, in the browser; with
    ``search_action``, Enter (or the button shown when nothing matches) runs that action with ``{"q": text}``.

    A spreadsheet-like table: ``sortable`` makes the headers sort the rows (click again to reverse; numbers sort as
    numbers, empty cells last), ``column_filter`` (the dropdown's label) lists the columns' ``group`` values and
    shows only the chosen group's columns, ``row_filter`` lists the rows' ``group`` values and shows only the chosen
    group's rows. All of it happens in the browser.
    """

    return {
        "title": title,
        "columns": [dict(c) for c in columns],
        "rows": [dict(r) for r in rows],
        "empty": empty,
        "note": note,
        "search": search,
        "search_action": search_action,
        "sortable": sortable,
        "column_filter": column_filter[:40],
        "row_filter": row_filter[:40],
    }
