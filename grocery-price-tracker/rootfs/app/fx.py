"""The daily SGD/MYR exchange rate, so prices can be shown in both currencies.

Sources, tried in order through the same polite client as the shops (robots.txt,
spacing, honest failures):

1. open.er-api.com: a free market rate aggregated by ExchangeRate-API, updated daily.
2. Frankfurter (api.frankfurter.app): the European Central Bank's reference rates.
3. Bank Negara Malaysia's open API (the noon interbank middle rate). It is behind
   Cloudflare and may answer some clients with a challenge: that counts as a
   failure, never something to get around.

A conversion is always marked as approximate ("≈") in the panel; the comparison
within one currency stays exact.
"""

from __future__ import annotations

import datetime as dt
import email.utils
import json
import math
from collections.abc import Callable
from dataclasses import dataclass

import net
from db import Database, Rate

ERAPI_URL = "https://open.er-api.com/v6/latest/SGD"
FRANKFURTER_URL = "https://api.frankfurter.app/latest?from=SGD&to=MYR"
BNM_URL = "https://api.bnm.gov.my/public/exchange-rate/SGD?session=1200&quote=rm"
BNM_ACCEPT = "application/vnd.BNM.API.v1+json"
STALE_DAYS = 3
KEEP_DAYS = 90
SANE = (1.0, 10.0)  # 1 S$ in RM; anything outside is a parsing mistake


class FxError(ValueError):
    """No source gave a usable rate."""


@dataclass(frozen=True, slots=True)
class Rates:
    """Converts between MYR and SGD with one rate (1 SGD = ``sgd_myr`` MYR)."""

    sgd_myr: float
    day: str = ""
    source: str = ""

    def convert(self, value: float, from_currency: str, to_currency: str) -> float | None:
        if from_currency == to_currency:
            return value
        if (from_currency, to_currency) == ("SGD", "MYR"):
            return value * self.sgd_myr
        if (from_currency, to_currency) == ("MYR", "SGD"):
            return value / self.sgd_myr
        return None

    def stale(self, today: dt.date) -> bool:
        try:
            return (today - dt.date.fromisoformat(self.day)).days > STALE_DAYS
        except ValueError:
            return True


def _number(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        raise FxError("the rate is missing")
    try:
        rate = float(value)
    except ValueError:
        raise FxError("the rate is not a number") from None
    if not math.isfinite(rate) or not SANE[0] <= rate <= SANE[1]:
        raise FxError(f"the rate {rate} is out of range")
    return rate


def _mapping(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        raise FxError("unexpected answer")
    return {str(k): v for k, v in value.items()}


def _day(text: object, fallback: dt.date) -> str:
    try:
        return dt.date.fromisoformat(str(text)[:10]).isoformat()
    except ValueError:
        return fallback.isoformat()


def parse_erapi(body: str, today: dt.date) -> Rate:
    data = _mapping(json.loads(body))
    if data.get("result") != "success" or data.get("base_code") != "SGD":
        raise FxError("open.er-api.com did not answer with SGD rates")
    stamp = (
        email.utils.parsedate_to_datetime(str(data.get("time_last_update_utc") or ""))
        if data.get("time_last_update_utc")
        else None
    )
    day = stamp.date().isoformat() if stamp else today.isoformat()
    return Rate(day, "SGD", "MYR", _number(_mapping(data.get("rates")).get("MYR")), "ExchangeRate-API")


def parse_frankfurter(body: str, today: dt.date) -> Rate:
    data = _mapping(json.loads(body))
    if data.get("base") != "SGD":
        raise FxError("Frankfurter did not answer with SGD rates")
    return Rate(_day(data.get("date"), today), "SGD", "MYR", _number(_mapping(data.get("rates")).get("MYR")), "ECB")


def parse_bnm(body: str, today: dt.date) -> Rate:
    data = _mapping(_mapping(json.loads(body)).get("data"))
    if data.get("currency_code") != "SGD":
        raise FxError("BNM did not answer with SGD")
    unit = data.get("unit") or 1
    rate = _mapping(data.get("rate"))
    middle = rate.get("middle_rate")
    if middle is None and rate.get("buying_rate") is not None and rate.get("selling_rate") is not None:
        middle = (_number(rate["buying_rate"]) + _number(rate["selling_rate"])) / 2
    per_unit = _number(middle) / (float(unit) if isinstance(unit, int | float) and unit else 1.0)
    return Rate(_day(rate.get("date"), today), "SGD", "MYR", _number(per_unit), "Bank Negara Malaysia")


SOURCES: tuple[tuple[str, str, str, Callable[[str, dt.date], Rate]], ...] = (
    ("ExchangeRate-API", ERAPI_URL, "application/json", parse_erapi),
    ("ECB (Frankfurter)", FRANKFURTER_URL, "application/json", parse_frankfurter),
    ("Bank Negara Malaysia", BNM_URL, BNM_ACCEPT, parse_bnm),
)


def fetch(client: net.Polite, today: dt.date) -> tuple[Rate, list[str]]:
    """The first usable rate, and what went wrong with the sources tried before it."""

    problems: list[str] = []
    for name, url, accept, parse in SOURCES:
        try:
            answer = client.request(url, accept=accept)
            return parse(answer.text(), today), problems
        except (net.NetError, FxError, ValueError) as err:
            problems.append(f"{name}: {str(err)[:160]}")
    raise FxError("no exchange rate source answered (" + "; ".join(problems) + ")")


def update(db: Database, client: net.Polite, today: dt.date) -> str:
    """Fetch today's rate, keep it and prune old ones; the message for the panel."""

    client.start_run(12)
    try:
        rate, problems = fetch(client, today)
    finally:
        client.start_run(None)
    db.add_rate(rate)
    db.prune_rates((today - dt.timedelta(days=KEEP_DAYS)).isoformat())
    message = f"Exchange rate: 1 S$ = RM {rate.rate:.4f} ({rate.source}, {rate.day})"
    if problems:
        message += f"; skipped {', '.join(p.split(':', 1)[0] for p in problems)}"
    return message


def current(db: Database) -> Rates | None:
    rate = db.latest_rate()
    return None if rate is None else Rates(rate.rate, rate.day, rate.source)
