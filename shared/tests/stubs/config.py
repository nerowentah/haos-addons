"""Stands in for an app's config module: supervisor.py and apphost.py read the options through it."""

from __future__ import annotations

from dataclasses import dataclass


class ConfigError(ValueError):
    """The options are invalid."""


@dataclass(frozen=True, slots=True)
class Config:
    """The one option the tests use."""

    name: str


def load_options() -> dict[str, object]:
    """No saved options."""

    return {}


def load_config(raw: dict[str, object]) -> Config:
    """Valid when ``name`` is a non-empty text."""

    name = raw.get("name")
    if not isinstance(name, str) or not name:
        raise ConfigError("name is required")
    return Config(name)
