"""KPDN PriceCatcher (Malaysia's official open price data, CC BY 4.0, via data.gov.my).

The lookups (``lookup_premise.csv``, ``lookup_item.csv``) are refreshed weekly.
The month's prices (``pricecatcher_YYYY-MM.csv``, about 45 MB, updated daily)
are streamed line by line and only rows for supermarkets / hypermarkets in the
areas the user chose are kept; an unchanged file (same ETag) is not read again.
"""

from __future__ import annotations

import codecs
import csv
import datetime as dt
import logging
import re
import urllib.error
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import IO

import net
import safehttp
from db import Database

_LOGGER = logging.getLogger(__name__)

BASE = "https://storage.data.gov.my/pricecatcher"
PREMISE_TYPES = ("Pasar Raya / Supermarket", "Hypermarket")
LOOKUP_DAYS = 7
KEEP_DAYS = 31  # PriceCatcher rows kept (the tracked items' own history is in price_history)
MAX_STREAM_BYTES = 400 * 1024 * 1024
BATCH = 5000
HTTP_NOT_MODIFIED = 304
HTTP_NOT_FOUND = 404
# premise name prefix -> chain shown next to the online vendors
CHAINS: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(pattern, re.IGNORECASE), name)
    for pattern, name in (
        (r"^lotus'?s|^tesco", "Lotus's"),
        (r"^aeon big", "AEON BIG"),
        (r"^aeon", "AEON"),
        (r"^mydin", "Mydin"),
        (r"^giant", "Giant"),
        (r"^econsave", "Econsave"),
        (r"^jaya grocer", "Jaya Grocer"),
        (r"^village grocer", "Village Grocer"),
        (r"^nsk", "NSK"),
        (r"^tf\b|^tf value", "TF Value-Mart"),
        (r"^the store", "The Store"),
        (r"^servay", "Servay"),
        (r"^billion", "Billion"),
        (r"^hero", "Hero"),
        (r"^emart", "Emart"),
        (r"^segi", "Segi Fresh"),
        (r"^99 speedmart", "99 Speedmart"),
        (r"^cks", "CKS"),
        (r"^family", "Family Store"),
        (r"^mercato", "Mercato"),
        (r"^bataras", "Bataras"),
        (r"^everwin", "Everwin"),
        (r"^pantai", "Pantai"),
    )
)

type Opener = Callable[[str, dict[str, str]], AbstractContextManager[IO[bytes]]]


class PriceCatcherError(RuntimeError):
    """The import could not be done (the message is shown in the panel)."""


def chain_of(premise: str) -> str:
    for pattern, name in CHAINS:
        if pattern.search(premise.strip()):
            return name
    return ""


@dataclass(frozen=True, slots=True)
class Result:
    rows: int
    skipped: bool
    month: str
    message: str


def _open(url: str, headers: dict[str, str]) -> AbstractContextManager[IO[bytes]]:
    return safehttp.open_url(url, headers={"User-Agent": net.USER_AGENT, **headers}, timeout=120)


def _lines(stream: IO[bytes]) -> Iterator[str]:
    """Decoded lines of a streamed answer, stopping at MAX_STREAM_BYTES."""

    decoder = codecs.getincrementaldecoder("utf-8-sig")(errors="replace")
    total = 0
    tail = ""
    while True:
        chunk = stream.read(256 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > MAX_STREAM_BYTES:
            raise PriceCatcherError("The PriceCatcher file is larger than expected; import stopped")
        text = tail + decoder.decode(chunk)
        lines = text.split("\n")
        tail = lines.pop()
        for line in lines:
            yield line.removesuffix("\r")
    tail += decoder.decode(b"", final=True)
    if tail:
        yield tail.removesuffix("\r")


def _int(value: str) -> int | None:
    try:
        return int(float(value))
    except ValueError:
        return None


class PriceCatcher:
    """Imports PriceCatcher into the database."""

    def __init__(
        self,
        db: Database,
        client: net.Polite,
        *,
        opener: Opener = _open,
        today: Callable[[], dt.date] = dt.date.today,
    ) -> None:
        self.db = db
        self.client = client
        self.opener = opener
        self.today = today

    # -- lookups --------------------------------------------------------------------------------
    def lookups_due(self) -> bool:
        stamp = self.db.meta_get("pc_lookups_at")
        if not stamp or self.db.premise_count() == 0:
            return True
        try:
            return self.today() - dt.date.fromisoformat(stamp[:10]) >= dt.timedelta(days=LOOKUP_DAYS)
        except ValueError:
            return True

    def _csv(self, url: str) -> list[dict[str, str]]:
        with self.opener(url, {}) as stream:
            return list(csv.DictReader(_lines(stream)))

    def refresh_lookups(self) -> None:
        premises = []
        for row in self._csv(f"{BASE}/lookup_premise.csv"):
            code = _int(row.get("premise_code", ""))
            if code is None:
                continue
            name = (row.get("premise") or "").strip()
            premises.append(
                (
                    code,
                    name,
                    chain_of(name),
                    (row.get("premise_type") or "").strip(),
                    (row.get("state") or "").strip(),
                    (row.get("district") or "").strip(),
                    (row.get("address") or "").strip(),
                )
            )
        items = []
        for row in self._csv(f"{BASE}/lookup_item.csv"):
            code = _int(row.get("item_code", ""))
            if code is None or code < 0:
                continue
            items.append(
                (
                    code,
                    (row.get("item") or "").strip(),
                    (row.get("unit") or "").strip(),
                    (row.get("item_group") or "").strip(),
                    (row.get("item_category") or "").strip(),
                )
            )
        if not premises or not items:
            raise PriceCatcherError("The PriceCatcher lookup tables were empty; the format may have changed")
        self.db.replace_premises(premises)
        self.db.replace_pc_items(items)
        self.db.meta_set("pc_lookups_at", self.today().isoformat())
        _LOGGER.info("PriceCatcher lookups: %d premises, %d items", len(premises), len(items))

    # -- prices ------------------------------------------------------------------------------------
    def _month_rows(self, month: str, premises: set[int], since: str) -> tuple[int, bool]:  # noqa: PLR0912 - one CSV pass
        """Import one month's file; (rows kept, skipped because unchanged)."""

        url = f"{BASE}/pricecatcher_{month}.csv"
        etag_key = f"pc_etag_{month}"
        headers: dict[str, str] = {}
        etag = self.db.meta_get(etag_key)
        if etag:
            headers["If-None-Match"] = etag
        kept = 0
        batch: list[tuple[int, int, str, float]] = []
        try:
            with self.opener(url, headers) as stream:
                new_etag = ""
                info = getattr(stream, "headers", None)
                if info is not None:
                    new_etag = str(info.get("ETag") or "")
                reader = csv.reader(_lines(stream))
                header = next(reader, [])
                index = {name.strip(): i for i, name in enumerate(header)}
                try:
                    i_day, i_premise, i_item, i_price = (
                        index[k] for k in ("date", "premise_code", "item_code", "price")
                    )
                except KeyError as err:
                    raise PriceCatcherError(f"The PriceCatcher file has no {err} column; the format changed") from err
                for row in reader:
                    if len(row) <= max(i_day, i_premise, i_item, i_price):
                        continue
                    premise = _int(row[i_premise])
                    if premise is None or premise not in premises or row[i_day] < since:
                        continue
                    item = _int(row[i_item])
                    try:
                        price = float(row[i_price])
                    except ValueError:
                        continue
                    if item is None or price <= 0:
                        continue
                    batch.append((item, premise, row[i_day][:10], price))
                    if len(batch) >= BATCH:
                        self.db.add_pc_prices(batch)
                        kept += len(batch)
                        batch = []
        except urllib.error.HTTPError as err:
            if err.code == HTTP_NOT_MODIFIED:
                return 0, True
            raise
        if batch:
            self.db.add_pc_prices(batch)
            kept += len(batch)
        if new_etag:
            self.db.meta_set(etag_key, new_etag)
        return kept, False

    def sync(self) -> Result:
        if not self.client.allowed(f"{BASE}/lookup_item.csv"):
            raise PriceCatcherError("robots.txt of data.gov.my does not allow this download")
        if self.lookups_due():
            self.refresh_lookups()
        if not self.db.areas():
            return Result(0, True, "", "Choose at least one state or district in Vendors & sources")
        premises = self.db.premises_in_areas(PREMISE_TYPES)
        if not premises:
            return Result(0, True, "", "No supermarkets or hypermarkets in the chosen areas")
        today = self.today()
        since = (today - dt.timedelta(days=KEEP_DAYS)).isoformat()
        month = f"{today:%Y-%m}"
        try:
            rows, skipped = self._month_rows(month, premises, since)
        except urllib.error.HTTPError as err:
            if err.code != HTTP_NOT_FOUND:
                raise PriceCatcherError(f"data.gov.my answered HTTP {err.code}") from err
            previous = (today.replace(day=1) - dt.timedelta(days=1)).strftime("%Y-%m")
            _LOGGER.info("PriceCatcher %s is not published yet; using %s", month, previous)
            month = previous
            try:
                rows, skipped = self._month_rows(month, premises, since)
            except urllib.error.HTTPError as again:
                raise PriceCatcherError(f"data.gov.my answered HTTP {again.code}") from again
        except (OSError, ValueError) as err:
            raise PriceCatcherError(f"data.gov.my could not be reached: {err}") from err
        message = (
            f"PriceCatcher {month} unchanged since the last import"
            if skipped
            else f"PriceCatcher {month}: {rows} prices for {len(premises)} stores"
        )
        _LOGGER.info("%s", message)
        return Result(rows, skipped, month, message)
