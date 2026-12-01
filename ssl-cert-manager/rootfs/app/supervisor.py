"""Supervisor / Home Assistant Core API helpers (shared by the apps in this repo).

Edit this file in ``shared/app`` only, then run ``python tools/sync_shared.py``.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import quote

import redact
from config import load_options

_LOGGER = logging.getLogger(__name__)

SUPERVISOR_API = "http://supervisor"
SUPERVISOR_CORE_API = f"{SUPERVISOR_API}/core/api"
SUPERVISOR_TOKEN_ENV = "SUPERVISOR_TOKEN"  # noqa: S105 - env var name, not a secret
SUPERVISOR_TOKEN_ENV_CANDIDATES = (
    "SUPERVISOR_TOKEN",
    "SUPERVISOR_HASS_TOKEN",
    "HASSIO_TOKEN",
    "HOMEASSISTANT_TOKEN",
    "SUPERVISOR_API_TOKEN",
)
MOBILE_TARGET_PREFIX = "mobile_app_"
HTTP_TIMEOUT = 30
CORE_CONTROL_TIMEOUT = 300  # stopping or starting Core can take minutes
MAX_REPLY_BYTES = 32 * 1024 * 1024  # the largest replies (every service, every state) are a few MB
_CONTAINER_ENV_DIRS = (Path("/run/s6/container_environment"), Path("/run/s6-container-env"))


def merge_s6_environment() -> None:
    """Import s6 container environment vars into ``os.environ``.

    With ``init: false`` and no ``with-contenv`` wrapper the Supervisor-injected
    variables (``SUPERVISOR_TOKEN``, ``TZ``...) only live in the s6 env dir.
    Values carry a trailing newline that must be stripped for a valid header.
    """

    for directory in _CONTAINER_ENV_DIRS:
        if not directory.is_dir():
            continue
        for var in directory.iterdir():
            if not var.is_file() or not var.name:
                continue
            try:
                value = var.read_bytes().rstrip(b"\r\n\0").decode("utf-8", errors="replace")
            except OSError:
                continue
            if value:
                os.environ.setdefault(var.name, value)
    if hasattr(time, "tzset"):
        time.tzset()  # pick up the merged TZ so log lines use local time


def load_supervisor_token() -> str:
    """Return the supervisor token from the container environment ("" when missing)."""

    merge_s6_environment()
    for name in SUPERVISOR_TOKEN_ENV_CANDIDATES:
        value = os.environ.get(name, "")
        if value:
            if name != SUPERVISOR_TOKEN_ENV:
                _LOGGER.debug("Using %s for the supervisor token", name)
            redact.register(value)  # never in a log line, whatever ends up logging it
            return value

    visible = ", ".join(sorted(k for k in os.environ if k.startswith(("SUPERVISOR_", "HASS", "HOMEASSISTANT"))))
    _LOGGER.warning(
        "No supervisor token found; scanned %s. Supervisor env vars present: %s",
        ", ".join(SUPERVISOR_TOKEN_ENV_CANDIDATES),
        visible or "(none)",
    )
    return ""


class SupervisorError(RuntimeError):
    """Raised when a Supervisor or Core API call fails."""


def _segment(value: str) -> str:
    """``value`` as one path segment: it can never add a ``/``, ``?`` or ``..`` to the address."""

    if not value or value in {".", ".."}:
        raise SupervisorError("Invalid name in a Supervisor API path")
    return quote(value, safe="")


class Supervisor:
    """Thin JSON client for the Supervisor and the proxied Core REST API."""

    def __init__(self, token: str) -> None:
        self.token = token

    def _request(
        self, url: str, method: str = "GET", body: object | None = None, timeout: float = HTTP_TIMEOUT
    ) -> object:
        if not self.token:
            raise SupervisorError("No supervisor token available")
        request = urllib.request.Request(  # noqa: S310 - internal supervisor API
            url,
            data=None if body is None else json.dumps(body).encode("utf-8"),
            method=method,
            headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - internal supervisor API
                reply = response.read(MAX_REPLY_BYTES + 1)
        except urllib.error.HTTPError as err:
            raise SupervisorError(f"HTTP {err.code} from {method} {url.removeprefix(SUPERVISOR_API)}") from err
        except (urllib.error.URLError, OSError) as err:
            raise SupervisorError(f"{method} {url.removeprefix(SUPERVISOR_API)} failed: {err}") from err
        if len(reply) > MAX_REPLY_BYTES:
            raise SupervisorError(f"Reply from {url.removeprefix(SUPERVISOR_API)} is too large")
        if not reply:
            return None
        try:
            return json.loads(reply.decode("utf-8"))
        except ValueError as err:
            raise SupervisorError(f"Non-JSON reply from {url.removeprefix(SUPERVISOR_API)}") from err

    def core_get(self, path: str) -> object:
        """GET from the Core REST API (``path`` starts with '/')."""

        return self._request(f"{SUPERVISOR_CORE_API}{path}")

    def core_post(self, path: str, body: object) -> object:
        """POST to the Core REST API."""

        return self._request(f"{SUPERVISOR_CORE_API}{path}", "POST", body)

    def core_post_slow(self, path: str, body: object, timeout: float) -> object:
        """POST to the Core REST API, waiting up to ``timeout`` seconds (a service call that takes minutes)."""

        return self._request(f"{SUPERVISOR_CORE_API}{path}", "POST", body, timeout)

    def api_get(self, path: str, *, timeout: float = HTTP_TIMEOUT) -> dict[str, object]:
        """GET from the Supervisor API (``path`` starts with '/'): the ``data`` of the reply.

        ``timeout`` is for the slow calls (the disk usage scan walks every folder).
        """

        return self._data(path, timeout)

    def api_post(self, path: str, body: object | None = None, *, timeout: float = HTTP_TIMEOUT) -> dict[str, object]:
        """POST to the Supervisor API: the ``data`` of the reply ({} when it has none)."""

        reply = self._request(f"{SUPERVISOR_API}{path}", "POST", body, timeout)
        data = reply.get("data") if isinstance(reply, dict) else None
        return data if isinstance(data, dict) else {}

    def api_delete(self, path: str, body: object | None = None, *, timeout: float = HTTP_TIMEOUT) -> None:
        """DELETE on the Supervisor API (a missing resource is fine)."""

        try:
            self._request(f"{SUPERVISOR_API}{path}", "DELETE", body, timeout)
        except SupervisorError as err:
            if "HTTP 404" not in str(err):
                raise

    def core_delete(self, path: str) -> None:
        """DELETE on the Core REST API (a missing resource is fine)."""

        try:
            self._request(f"{SUPERVISOR_CORE_API}{path}", "DELETE")
        except SupervisorError as err:
            if "HTTP 404" not in str(err):
                raise

    def get_state(self, entity_id: str) -> dict[str, object] | None:
        """Return the state object of an entity, or None when it does not exist."""

        try:
            state = self.core_get(f"/states/{_segment(entity_id)}")
        except SupervisorError as err:
            if "HTTP 404" in str(err):
                return None
            raise
        return state if isinstance(state, dict) else None

    def mqtt_service(self) -> dict[str, object] | None:
        """The MQTT broker the Supervisor offers (``services: mqtt:want``), or None when there is none.

        Supervisor answers HTTP 400 while no app (e.g. Mosquitto) provides MQTT.
        Other failures (Supervisor unreachable) raise, so callers keep their current broker.
        """

        try:
            reply = self._request(f"{SUPERVISOR_API}/services/mqtt")
        except SupervisorError as err:
            if "HTTP 400" in str(err) or "HTTP 404" in str(err):
                return None
            raise
        data = reply.get("data") if isinstance(reply, dict) else None
        if not isinstance(data, dict) or not data.get("host"):
            return None
        return data

    def fetch_options(self) -> dict[str, object]:
        """Current saved options from the Supervisor (includes edits made in the Configuration tab)."""

        reply = self._request(f"{SUPERVISOR_API}/addons/self/info")
        data = reply.get("data") if isinstance(reply, dict) else None
        options = data.get("options") if isinstance(data, dict) else None
        if not isinstance(options, dict):
            raise SupervisorError("Supervisor returned no app options")
        return options

    def write_options(self, options: dict[str, object]) -> None:
        """Replace the saved options (the payload must be wrapped as {"options": ...})."""

        self._request(f"{SUPERVISOR_API}/addons/self/options", "POST", {"options": options})

    def _data(self, path: str, timeout: float = HTTP_TIMEOUT) -> dict[str, object]:
        reply = self._request(f"{SUPERVISOR_API}{path}", timeout=timeout)
        data = reply.get("data") if isinstance(reply, dict) else None
        if not isinstance(data, dict):
            raise SupervisorError(f"Supervisor returned no data for {path}")
        return data

    def self_ip(self) -> str | None:
        """This app's address on the internal hassio network (e.g. 172.30.33.4), or None."""

        value = self._data("/addons/self/info").get("ip_address")
        return str(value) if value else None

    def self_info(self) -> dict[str, object]:
        """This app's own Supervisor record (slug, hostname, ip_address...)."""

        return self._data("/addons/self/info")

    def addon_state(self, slug: str) -> str | None:
        """``started``/``stopped``... of another app, or None when it is not installed."""

        try:
            data = self._data(f"/addons/{_segment(slug)}/info")
        except SupervisorError as err:
            if "HTTP 400" in str(err) or "HTTP 404" in str(err):
                return None
            raise
        state = data.get("state")
        return str(state) if state else None

    def core_info(self) -> dict[str, object]:
        """Home Assistant Core's port and SSL setting (``/core/info``)."""

        return self._data("/core/info")

    def check_core_config(self) -> tuple[bool, str]:
        """Run Home Assistant's configuration check: (valid, errors)."""

        reply = self.core_post("/config/core/check_config", {})
        if not isinstance(reply, dict):
            raise SupervisorError("Unexpected reply from the configuration check")
        return reply.get("result") == "valid", str(reply.get("errors") or "")

    def restart_core(self) -> None:
        """Restart Home Assistant Core (the caller has asked the user first)."""

        self.core_post("/services/homeassistant/restart", {})

    def stop_core(self) -> None:
        """Stop Home Assistant Core (Supervisor API; needs ``hassio_role: manager``)."""

        self.api_post("/core/stop", timeout=CORE_CONTROL_TIMEOUT)

    def start_core(self) -> None:
        """Start Home Assistant Core."""

        self.api_post("/core/start", timeout=CORE_CONTROL_TIMEOUT)

    def core_responds(self) -> bool:
        """True once Core's REST API answers again (any HTTP answer but 502/503 counts)."""

        try:
            self.core_get("/")
        except SupervisorError as err:
            text = str(err)
            return text.startswith("HTTP ") and "HTTP 502" not in text and "HTTP 503" not in text
        return True

    def save_options(self, updates: dict[str, object]) -> None:
        """Merge ``updates`` into the saved options."""

        try:
            options = self.fetch_options()
        except SupervisorError:
            options = load_options()
        options.update(updates)
        self.write_options(options)

    def discover_mobile_targets(self) -> list[str] | None:
        """Every linked ``notify.mobile_app_*`` service name, or None when Home Assistant is unreachable."""

        try:
            services = self.core_get("/services")
        except SupervisorError:
            _LOGGER.warning("Could not list mobile-app notification targets; keeping the known phones")
            return None
        if not isinstance(services, list):
            return None
        names = {
            str(name)
            for entry in services
            if isinstance(entry, dict) and entry.get("domain") == "notify"
            for name in (entry.get("services") or {})
        }
        return sorted(name for name in names if name.startswith(MOBILE_TARGET_PREFIX))

    def notify(self, targets: list[str], title: str, message: str, notification_id: str) -> None:
        """Push to the given mobile apps, or create a persistent notification when there are none."""

        if targets:
            for target in targets:
                try:
                    self.core_post(f"/services/notify/{_segment(target)}", {"title": title, "message": message})
                    _LOGGER.info("Notification sent to '%s'", target)
                except SupervisorError:
                    _LOGGER.exception("Failed to send notification to '%s'", target)
            return
        try:
            self.core_post(
                "/services/persistent_notification/create",
                {"notification_id": notification_id, "title": title, "message": message},
            )
        except SupervisorError:
            _LOGGER.exception("Failed to create persistent notification")


def effective_targets(discovered: list[str], phones: dict[str, object]) -> list[str]:
    """Linked phones that are not switched off (new phones default to on)."""

    return [t for t in discovered if phones.get(t, True) is not False]


def merge_discovered(phones: dict[str, object], discovered: list[str]) -> dict[str, bool]:
    """Switches for exactly the linked phones: new phones on, unlinked phones dropped."""

    return {name: phones.get(name, True) is not False for name in discovered}


def overrides_from_options(raw_options: dict[str, object]) -> dict[str, bool]:
    """Phone switches from the retired ``notification_overrides`` option (migration)."""

    rows = raw_options.get("notification_overrides")
    prefs: dict[str, bool] = {}
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, dict) and str(row.get("name") or "").strip():
            prefs[str(row["name"]).strip()] = bool(row.get("notify", True))
    return prefs


def notification_id(prefix: str, account_id: str) -> str:
    """Persistent-notification id for an account (``prefix`` names the app, e.g. ``power_tnb_``)."""

    return prefix + re.sub(r"[^a-z0-9_]+", "_", account_id)
