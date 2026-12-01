"""Parse and validate the app options (/data/options.json)."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

CONFIG_PATH = Path("/data/options.json")

TRACE = 5
NOTICE = 25
type LogLevel = Literal["trace", "debug", "info", "notice", "warning", "error", "fatal"]
LOG_LEVELS: dict[LogLevel, int] = {
    "trace": TRACE,
    "debug": logging.DEBUG,
    "info": logging.INFO,
    "notice": NOTICE,
    "warning": logging.WARNING,
    "error": logging.ERROR,
    "fatal": logging.CRITICAL,
}
REFRESH_MIN, REFRESH_MAX, REFRESH_DEFAULT = 2, 60, 5
ROLLBACK_MIN, ROLLBACK_MAX, ROLLBACK_DEFAULT = 30, 600, 120
# Ports no rule may touch: SSH, DNS, the web (ingress and Home Assistant's own) and the HAOS debug SSH port.
PORT_MAX = 65535
BUILTIN_PROTECTED = frozenset({22, 53, 80, 443, 8099, 8123, 22222})


def parse_log_level(raw: dict[str, object]) -> LogLevel:
    """The ``log_level`` option, lower-cased ("info" when missing or unknown)."""

    value = str(raw.get("log_level") or "info").strip().lower()
    for level in LOG_LEVELS:
        if level == value:
            return level
    return "info"


def apply_log_level(name: LogLevel) -> None:
    """Set the root logger to ``name``."""

    logging.addLevelName(TRACE, "TRACE")
    logging.addLevelName(NOTICE, "NOTICE")
    logging.getLogger().setLevel(LOG_LEVELS[name])


class ConfigError(ValueError):
    """Raised when the app configuration is invalid."""


@dataclass(frozen=True, slots=True)
class Config:
    """Parsed app options (never changed in place: new options make a new Config).

    The firewall is never touched unless ``enforce_rules`` is on.
    """

    enforce_rules: bool = False
    refresh_seconds: int = REFRESH_DEFAULT
    rollback_seconds: int = ROLLBACK_DEFAULT
    resolve_dns: bool = False
    notify_on_new_destination: bool = False
    protected_ports: frozenset[int] = BUILTIN_PROTECTED
    log_level: LogLevel = "info"


def load_options(path: Path = CONFIG_PATH) -> dict[str, object]:
    """Read and parse the supervisor options file."""

    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as err:
        raise ConfigError(f"Configuration file not found at {path}") from err
    except json.JSONDecodeError as err:
        raise ConfigError(f"Invalid JSON in {path}: {err}") from err
    if not isinstance(raw, dict):
        raise ConfigError(f"Configuration root in {path} must be a mapping")
    return raw


def _switch(raw: dict[str, object], name: str, default: bool) -> bool:
    """A true/false option. Anything that is not exactly true or false is an error, never a guess."""

    value = raw.get(name, default)
    if not isinstance(value, bool):
        raise ConfigError(f"{name} must be true or false")
    return value


def _whole(raw: dict[str, object], name: str, default: int, low: int, high: int) -> int:
    value = raw.get(name, default)
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ConfigError(f"{name} must be a whole number from {low} to {high}")
    return value


def _ports(raw: dict[str, object]) -> frozenset[int]:
    value = raw.get("protected_ports") or []
    if not isinstance(value, list):
        raise ConfigError("protected_ports must be a list of port numbers")
    extra: set[int] = set()
    for port in value:
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= PORT_MAX:
            raise ConfigError("protected_ports must be whole numbers from 1 to 65535")
        extra.add(port)
    return BUILTIN_PROTECTED | extra


def load_config(raw: dict[str, object]) -> Config:
    """Validate raw options and produce a Config (everything is optional)."""

    return Config(
        enforce_rules=_switch(raw, "enforce_rules", False),
        refresh_seconds=_whole(raw, "refresh_seconds", REFRESH_DEFAULT, REFRESH_MIN, REFRESH_MAX),
        rollback_seconds=_whole(raw, "rollback_seconds", ROLLBACK_DEFAULT, ROLLBACK_MIN, ROLLBACK_MAX),
        resolve_dns=_switch(raw, "resolve_dns", False),
        notify_on_new_destination=_switch(raw, "notify_on_new_destination", False),
        protected_ports=_ports(raw),
        log_level=parse_log_level(raw),
    )
