"""The cheapest view: every item's price at every vendor, the cheapest store per item, and basket totals.

Prices are ranked within one currency (RM with RM, S$ with S$). With the
daily exchange rate (``fx.Rates``) the cheapest *anywhere* is worked out too,
after converting to one display currency; that view is marked approximate. An
offer counts when its last check worked, it is not out of
stock and it was read within twice the parse interval; older ones are shown
as stale but never ranked.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import units
from db import CURRENCY, InventoryRow, Item, Offer, Vendor
from fx import Rates

# vendors of one chain share one column in the price matrix
VENDOR_CHAIN = {"lotuss": "Lotus's", "aeon": "AEON", "jaya-grocer": "Jaya Grocer", "village-grocer": "Village Grocer"}


@dataclass(frozen=True, slots=True)
class PriceRow:
    """One price of one item at one vendor."""

    store_key: str  # "v:<vendor id>"
    store: str
    currency: str
    price: float
    regular_price: float | None
    unit_price: float | None
    unit_label: str
    url: str
    in_stock: bool | None
    checked: str
    usable: bool
    note: str = ""
    offer_id: int | None = None
    group: str = ""  # the matrix column: the vendor's chain
    size: str = ""  # the pack size as a label ("350 g"), "" when unknown
    barcode: str = ""

    @property
    def rank_key(self) -> tuple[float, float]:
        return (self.price, self.unit_price if self.unit_price is not None else float("inf"))


@dataclass(slots=True)
class ItemPrices:
    item: Item
    need: float
    rows: list[PriceRow] = field(default_factory=list)
    problems: dict[str, str] = field(default_factory=dict)  # matrix column -> why a page there has no price
    barcodes: tuple[str, ...] = ()  # every barcode of the item's product pages; two or more: they differ

    @property
    def by_unit(self) -> bool:
        """Whether every usable price has a unit price in the same unit, so packs can be compared by it."""

        usable = [r for r in self.rows if r.usable]
        return all(r.unit_price is not None for r in usable) and len({r.unit_label for r in usable}) == 1

    @property
    def sizes_differ(self) -> bool:
        return len({r.size for r in self.rows if r.usable and r.size}) > 1

    def comparable(self, row: PriceRow, rates: Rates | None, display: str) -> float | None:
        """What ``row`` is ranked by across stores, in ``display``: the unit price when ``by_unit``."""

        value = row.unit_price if self.by_unit and row.unit_price is not None else row.price
        if row.currency == display:
            return value
        return rates.convert(value, row.currency, display) if rates else None

    def best_value(self, rates: Rates | None, display: str) -> PriceRow | None:
        """The best buy in either country: by unit price when the packs allow it, else by pack price."""

        found = [(v, r) for r in self.rows if r.usable and (v := self.comparable(r, rates, display)) is not None]
        return min(found, key=lambda pair: (pair[0], pair[1].rank_key))[1] if found else None

    def best(self, currency: str) -> PriceRow | None:
        usable = [r for r in self.rows if r.usable and r.currency == currency]
        return min(usable, key=lambda r: r.rank_key) if usable else None

    def best_unit(self, currency: str) -> PriceRow | None:
        usable = [r for r in self.rows if r.usable and r.currency == currency and r.unit_price is not None]
        return min(usable, key=lambda r: r.unit_price or 0.0) if usable else None

    @property
    def currencies(self) -> list[str]:
        return sorted({r.currency for r in self.rows})

    def best_anywhere(self, rates: Rates | None, display: str) -> tuple[PriceRow, float] | None:
        """The cheapest usable price in either country, converted to ``display``; (row, converted price)."""

        found: list[tuple[float, PriceRow]] = []
        for row in self.rows:
            if not row.usable:
                continue
            value = (
                row.price
                if row.currency == display
                else rates.convert(row.price, row.currency, display)
                if rates
                else None
            )
            if value is not None:
                found.append((value, row))
        if not found:
            return None
        value, row = min(found, key=lambda pair: (pair[0], pair[1].rank_key))
        return row, round(value, 2)


@dataclass(frozen=True, slots=True)
class StoreTotal:
    store_key: str
    store: str
    total: float
    covered: int
    missing: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Basket:
    currency: str
    items: int  # to-buy items with at least one usable price in this currency
    split_total: float
    split: dict[str, list[tuple[str, float, float, str]]]  # store -> [(item name, qty, line total, url)]
    single: tuple[StoreTotal, ...]  # best first


def _parse(stamp: str | None) -> dt.datetime | None:
    if not stamp:
        return None
    try:
        moment = dt.datetime.fromisoformat(stamp)
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=dt.UTC)


def needed(item: Item, inventory: Sequence[InventoryRow]) -> float:
    """What to buy: the item's own to-buy quantity plus what linked inventory rows are short of."""

    short = sum(max(row.min_qty - row.qty, 0.0) for row in inventory if row.item_id == item.id and row.low)
    return round(item.to_buy_qty + short, 3)


def _size_label(offer: Offer) -> str:
    size = (
        units.parse_size(offer.size)
        or units.parse_size(offer.title)
        or units.parse_size(urlsplit(offer.url).path.replace("-", " "))
    )
    return size.label if size else ""


def offer_row(offer: Offer, vendor: Vendor, now: dt.datetime, parse_days: int) -> PriceRow | None:
    if offer.price is None:
        return None
    last_ok = _parse(offer.last_ok)
    fresh = last_ok is not None and now - last_ok <= dt.timedelta(days=2 * parse_days)
    usable = bool(offer.valid) and offer.in_stock is not False and fresh and vendor.enabled
    note = (
        "entered by hand"
        if offer.manual and usable
        else "out of stock"
        if offer.in_stock is False
        else "last check failed"
        if not offer.valid
        else "stale"
        if not fresh
        else "vendor off"
        if not vendor.enabled
        else ""
    )
    return PriceRow(
        store_key=f"v:{vendor.id}",
        store=vendor.name,
        currency=offer.currency or vendor.currency,
        price=offer.price,
        regular_price=offer.regular_price,
        unit_price=offer.unit_price,
        unit_label=offer.unit_label,
        url=offer.url,
        in_stock=offer.in_stock,
        checked=offer.last_ok or "",
        usable=usable,
        note=note,
        offer_id=offer.id,
        group=VENDOR_CHAIN.get(vendor.key, vendor.name),
        size=_size_label(offer),
        barcode=offer.barcode,
    )


def build(  # noqa: PLR0913 - everything the view combines
    items: Sequence[Item],
    offers: Sequence[Offer],
    vendors: Sequence[Vendor],
    inventory: Sequence[InventoryRow],
    *,
    parse_days: int,
    now: dt.datetime | None = None,
) -> list[ItemPrices]:
    """Every item with all its prices."""

    moment = now or dt.datetime.now(dt.UTC)
    by_vendor = {v.id: v for v in vendors}
    out: list[ItemPrices] = []
    for item in items:
        entry = ItemPrices(item, needed(item, inventory))
        for offer in offers:
            vendor = by_vendor.get(offer.vendor_id)
            if offer.item_id != item.id or vendor is None:
                continue
            row = offer_row(offer, vendor, moment, parse_days)
            if row is not None:
                entry.rows.append(row)
            elif offer.status not in {"ok", "unchecked"}:
                entry.problems[VENDOR_CHAIN.get(vendor.key, vendor.name)] = offer.status
        entry.rows.sort(key=lambda r: (not r.usable, r.currency, r.rank_key))
        entry.barcodes = tuple(sorted({o.barcode for o in offers if o.item_id == item.id and o.barcode}))
        out.append(entry)
    return out


def baskets(prices: Sequence[ItemPrices]) -> list[Basket]:
    """Per currency: the cheapest split across stores, and every store's total for what it stocks."""

    wanted = [p for p in prices if p.need > 0]
    result: list[Basket] = []
    for currency in sorted({r.currency for p in wanted for r in p.rows if r.usable}):
        split: dict[str, list[tuple[str, float, float, str]]] = {}
        split_total = 0.0
        stores: dict[str, tuple[str, float, int]] = {}
        counted = 0
        for entry in wanted:
            best = entry.best(currency)
            if best is None:
                continue
            counted += 1
            line = round(best.price * entry.need, 2)
            split.setdefault(best.store, []).append((entry.item.name, entry.need, line, best.url))
            split_total += line
            cheapest_here: dict[str, PriceRow] = {}
            for row in entry.rows:
                if row.usable and row.currency == currency:
                    current = cheapest_here.get(row.store_key)
                    if current is None or row.rank_key < current.rank_key:
                        cheapest_here[row.store_key] = row
            for key, row in cheapest_here.items():
                name, total, covered = stores.get(key, (row.store, 0.0, 0))
                stores[key] = (name, total + row.price * entry.need, covered + 1)
        names = [e.item.name for e in wanted if e.best(currency) is not None]
        single = []
        for key, (name, total, covered) in stores.items():
            have = {
                e.item.name
                for e in wanted
                if any(r.store_key == key and r.usable and r.currency == currency for r in e.rows)
            }
            single.append(StoreTotal(key, name, round(total, 2), covered, tuple(n for n in names if n not in have)))
        single.sort(key=lambda s: (-s.covered, s.total))
        result.append(Basket(currency, counted, round(split_total, 2), split, tuple(single)))
    return result


def anywhere_total(prices: Sequence[ItemPrices], rates: Rates | None, display: str) -> tuple[float, int]:
    """Buy every to-buy item wherever it is cheapest in either country: (total in ``display``, items priced)."""

    total = 0.0
    counted = 0
    for entry in prices:
        if entry.need <= 0:
            continue
        best = entry.best_anywhere(rates, display)
        if best is None:
            continue
        counted += 1
        total += best[1] * entry.need
    return round(total, 2), counted


@dataclass(frozen=True, slots=True)
class MatrixColumn:
    """One store column of the price matrix: a chain, with the currency of its country."""

    group: str
    currency: str


def matrix_columns(vendors: Sequence[Vendor]) -> list[MatrixColumn]:
    """The store columns: every enabled vendor (Malaysia first); vendors of one chain share a column."""

    columns: list[MatrixColumn] = []
    seen: set[str] = set()
    for vendor in sorted((v for v in vendors if v.enabled), key=lambda v: (v.country != "MY", not v.preset, v.name)):
        group = VENDOR_CHAIN.get(vendor.key, vendor.name)
        if group not in seen:
            seen.add(group)
            columns.append(MatrixColumn(group, vendor.currency))
    return columns


def cheapest_in(entry: ItemPrices, group: str) -> PriceRow | None:
    """The row to show in one matrix cell: the cheapest usable price of that chain, else its latest unusable one."""

    rows = [r for r in entry.rows if r.group == group]
    usable = [r for r in rows if r.usable]
    if usable:
        return min(usable, key=lambda r: r.rank_key)
    return rows[0] if rows else None


@dataclass(frozen=True, slots=True)
class StorePick:
    """One item that is cheapest at one store (within its currency), and what the next-best store charges."""

    group: str
    currency: str
    entry: ItemPrices
    row: PriceRow
    next_best: PriceRow | None


def cheapest_by_store(prices: Sequence[ItemPrices]) -> list[StorePick]:
    """For every store: the items it sells cheaper than any other store (equal prices count for each store).

    Compared within one currency, like the shopping list; a store's cheapest offer of the chain counts.
    """

    picks: list[StorePick] = []
    for entry in prices:
        for currency in entry.currencies:
            per_store: dict[str, PriceRow] = {}
            for row in entry.rows:
                if row.usable and row.currency == currency:
                    current = per_store.get(row.group)
                    if current is None or row.rank_key < current.rank_key:
                        per_store[row.group] = row
            if not per_store:
                continue
            lowest = min(row.price for row in per_store.values())
            for group, row in per_store.items():
                if row.price > lowest:
                    continue
                others = [r for g, r in per_store.items() if g != group]
                next_best = min(others, key=lambda r: r.rank_key) if others else None
                picks.append(StorePick(group, currency, entry, row, next_best))
    picks.sort(key=lambda p: (p.currency != CURRENCY["MY"], p.group, p.entry.item.name.lower()))
    return picks
