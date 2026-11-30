"""Parse and validate the app options (/data/options.json)."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

CONFIG_PATH = Path("/data/options.json")
DATA_DB = Path("/data/prices.db")
SHARE_DB = Path("/share/grocery-price-tracker/prices.db")

TRACE = 5
NOTICE = 25
type LogLevel = Literal["trace", "debug", "info", "notice", "warning", "error", "fatal"]
type DbLocation = Literal["data", "share"]
type DisplayCurrency = Literal["MYR", "SGD"]
LOG_LEVELS: dict[LogLevel, int] = {
    "trace": TRACE,
    "debug": logging.DEBUG,
    "info": logging.INFO,
    "notice": NOTICE,
    "warning": logging.WARNING,
    "error": logging.ERROR,
    "fatal": logging.CRITICAL,
}
POSTCODE_MY = re.compile(r"(\d{5})?")
POSTCODE_SG = re.compile(r"(\d{6})?")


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
    """Parsed app options (never changed in place: new options make a new Config)."""

    postcode_my: str = ""
    postcode_sg: str = ""
    price_parse_days: int = 7
    validity_check_hour: int = 4
    pricecatcher: bool = True
    pricecatcher_hour: int = 13
    history_days: int = 180
    db_location: DbLocation = "data"
    fx: bool = True
    fx_hour: int = 10
    display_currency: DisplayCurrency = "MYR"
    notify_on_failure: bool = True
    notify_on_price_drop: bool = True
    log_level: LogLevel = "info"

    @property
    def db_path(self) -> Path:
        """Where the SQLite database lives."""

        return SHARE_DB if self.db_location == "share" else DATA_DB

    def postcode(self, country: str) -> str:
        """The preset postcode for a country ("" when not set)."""

        return self.postcode_my if country == "MY" else self.postcode_sg if country == "SG" else ""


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
    value = raw.get(name, default)
    if not isinstance(value, bool):
        raise ConfigError(f"{name} must be true or false")
    return value


def _whole(raw: dict[str, object], name: str, default: int, low: int, high: int) -> int:
    value = raw.get(name, default)
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ConfigError(f"{name} must be a whole number from {low} to {high}")
    return value


def _postcode(raw: dict[str, object], name: str, pattern: re.Pattern[str], digits: int) -> str:
    value = raw.get(name)
    text = "" if value is None else str(value).strip()
    if not pattern.fullmatch(text):
        raise ConfigError(f"{name} must be empty or a {digits}-digit postcode")
    return text


def _location(raw: dict[str, object]) -> DbLocation:
    value = str(raw.get("db_location") or "data").strip().lower()
    if value == "share":
        return "share"
    if value == "data":
        return "data"
    raise ConfigError("db_location must be data or share")


def _display_currency(raw: dict[str, object]) -> DisplayCurrency:
    value = str(raw.get("display_currency") or "MYR").strip().upper()
    if value == "SGD":
        return "SGD"
    if value == "MYR":
        return "MYR"
    raise ConfigError("display_currency must be MYR or SGD")


def load_config(raw: dict[str, object]) -> Config:
    """Validate raw options and produce a Config (everything is optional)."""

    return Config(
        postcode_my=_postcode(raw, "postcode_my", POSTCODE_MY, 5),
        postcode_sg=_postcode(raw, "postcode_sg", POSTCODE_SG, 6),
        price_parse_days=_whole(raw, "price_parse_days", 7, 1, 30),
        validity_check_hour=_whole(raw, "validity_check_hour", 4, 0, 23),
        pricecatcher=_switch(raw, "pricecatcher", True),
        pricecatcher_hour=_whole(raw, "pricecatcher_hour", 13, 0, 23),
        history_days=_whole(raw, "history_days", 180, 30, 730),
        db_location=_location(raw),
        fx=_switch(raw, "fx", True),
        fx_hour=_whole(raw, "fx_hour", 10, 0, 23),
        display_currency=_display_currency(raw),
        notify_on_failure=_switch(raw, "notify_on_failure", True),
        notify_on_price_drop=_switch(raw, "notify_on_price_drop", True),
        log_level=parse_log_level(raw),
    )
