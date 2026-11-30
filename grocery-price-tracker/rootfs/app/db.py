"""The SQLite database: vendors, the tracking list, product URLs (offers), prices, home inventory, PriceCatcher.

One connection shared by the threads behind one lock; WAL journal; foreign keys
on; schema versions in ``PRAGMA user_version``. Every query is parameterised.
Rows come back as frozen dataclasses.

``python3 db.py --checkpoint`` (the app's ``backup_pre``) folds the WAL into the
main file so a backup holds a consistent database.
"""

from __future__ import annotations

import datetime as dt
import sqlite3
import sys
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from config import DATA_DB, SHARE_DB

SCHEMA_VERSION = 3
COUNTRIES = ("MY", "SG")
CURRENCY = {"MY": "MYR", "SG": "SGD"}
SYMBOL = {"MYR": "RM", "SGD": "S$"}

_SCHEMA_V1 = """
CREATE TABLE vendors (
  id INTEGER PRIMARY KEY,
  key TEXT NOT NULL UNIQUE,
  name TEXT NOT NULL,
  country TEXT NOT NULL CHECK (country IN ('MY', 'SG')),
  currency TEXT NOT NULL,
  adapter TEXT NOT NULL,
  base_url TEXT NOT NULL,
  outlet TEXT NOT NULL DEFAULT '',
  postcode TEXT NOT NULL DEFAULT '',
  enabled INTEGER NOT NULL DEFAULT 1,
  preset INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'unchecked',
  status_reason TEXT NOT NULL DEFAULT '',
  can_search INTEGER NOT NULL DEFAULT 0,
  last_checked TEXT
);
CREATE TABLE items (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  brand TEXT NOT NULL DEFAULT '',
  size TEXT NOT NULL DEFAULT '',
  category TEXT NOT NULL DEFAULT '',
  target_price REAL,
  to_buy_qty REAL NOT NULL DEFAULT 0,
  notes TEXT NOT NULL DEFAULT '',
  created TEXT NOT NULL
);
CREATE TABLE offers (
  id INTEGER PRIMARY KEY,
  item_id INTEGER REFERENCES items(id) ON DELETE SET NULL,
  vendor_id INTEGER NOT NULL REFERENCES vendors(id) ON DELETE CASCADE,
  url TEXT NOT NULL,
  custom INTEGER NOT NULL DEFAULT 0,
  external_id TEXT NOT NULL DEFAULT '',
  title TEXT NOT NULL DEFAULT '',
  price REAL,
  regular_price REAL,
  currency TEXT NOT NULL DEFAULT '',
  size TEXT NOT NULL DEFAULT '',
  unit_price REAL,
  unit_label TEXT NOT NULL DEFAULT '',
  in_stock INTEGER,
  valid INTEGER,
  status TEXT NOT NULL DEFAULT 'unchecked',
  status_reason TEXT NOT NULL DEFAULT '',
  parse_method TEXT NOT NULL DEFAULT '',
  last_checked TEXT,
  last_changed TEXT,
  last_ok TEXT,
  next_check TEXT,
  UNIQUE (vendor_id, url)
);
CREATE INDEX offers_item ON offers (item_id);
CREATE INDEX offers_due ON offers (next_check);
CREATE TABLE price_history (
  offer_id INTEGER NOT NULL REFERENCES offers(id) ON DELETE CASCADE,
  day TEXT NOT NULL,
  price REAL NOT NULL,
  regular_price REAL,
  PRIMARY KEY (offer_id, day)
);
CREATE TABLE inventory (
  id INTEGER PRIMARY KEY,
  item_id INTEGER REFERENCES items(id) ON DELETE SET NULL,
  name TEXT NOT NULL,
  qty REAL NOT NULL DEFAULT 0,
  unit TEXT NOT NULL DEFAULT '',
  location TEXT NOT NULL DEFAULT '',
  expiry TEXT,
  min_qty REAL NOT NULL DEFAULT 0,
  updated TEXT NOT NULL
);
CREATE TABLE areas (
  id INTEGER PRIMARY KEY,
  state TEXT NOT NULL,
  district TEXT NOT NULL DEFAULT '',
  UNIQUE (state, district)
);
CREATE TABLE pc_premises (
  code INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  chain TEXT NOT NULL DEFAULT '',
  premise_type TEXT NOT NULL DEFAULT '',
  state TEXT NOT NULL DEFAULT '',
  district TEXT NOT NULL DEFAULT '',
  address TEXT NOT NULL DEFAULT ''
);
CREATE TABLE pc_items (
  code INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  unit TEXT NOT NULL DEFAULT '',
  item_group TEXT NOT NULL DEFAULT '',
  category TEXT NOT NULL DEFAULT ''
);
CREATE TABLE pc_prices (
  item_code INTEGER NOT NULL,
  premise_code INTEGER NOT NULL,
  day TEXT NOT NULL,
  price REAL NOT NULL,
  PRIMARY KEY (item_code, premise_code, day)
);
CREATE INDEX pc_prices_day ON pc_prices (day);
CREATE TABLE item_pc_links (
  item_id INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
  pc_item INTEGER NOT NULL,
  PRIMARY KEY (item_id, pc_item)
);
CREATE TABLE runs (
  id INTEGER PRIMARY KEY,
  kind TEXT NOT NULL,
  started TEXT NOT NULL,
  finished TEXT,
  ok INTEGER,
  checked INTEGER NOT NULL DEFAULT 0,
  changed INTEGER NOT NULL DEFAULT 0,
  errors INTEGER NOT NULL DEFAULT 0,
  message TEXT NOT NULL DEFAULT ''
);
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""
_SCHEMA_V3 = """
CREATE TABLE fx_rates (
  day TEXT NOT NULL,
  base TEXT NOT NULL,
  quote TEXT NOT NULL,
  rate REAL NOT NULL,
  source TEXT NOT NULL DEFAULT '',
  fetched TEXT NOT NULL,
  PRIMARY KEY (day, base, quote)
);
UPDATE offers SET currency = (SELECT v.currency FROM vendors v WHERE v.id = offers.vendor_id)
  WHERE EXISTS (SELECT 1 FROM vendors v WHERE v.id = offers.vendor_id AND v.currency != offers.currency);
"""


def now_iso() -> str:
    return dt.datetime.now(dt.UTC).replace(microsecond=0).isoformat()


@dataclass(frozen=True, slots=True)
class Vendor:
    id: int
    key: str
    name: str
    country: str
    currency: str
    adapter: str
    base_url: str
    outlet: str
    postcode: str
    enabled: bool
    preset: bool
    status: str
    status_reason: str
    can_search: bool
    last_checked: str | None


@dataclass(frozen=True, slots=True)
class Item:
    id: int
    name: str
    brand: str
    size: str
    category: str
    target_price: float | None
    to_buy_qty: float
    notes: str
    created: str


@dataclass(frozen=True, slots=True)
class Offer:
    id: int
    item_id: int | None
    vendor_id: int
    url: str
    custom: bool
    external_id: str
    title: str
    price: float | None
    regular_price: float | None
    currency: str
    size: str
    unit_price: float | None
    unit_label: str
    in_stock: bool | None
    valid: bool | None
    status: str
    status_reason: str
    parse_method: str
    last_checked: str | None
    last_changed: str | None
    last_ok: str | None
    next_check: str | None
    manual: bool = False


@dataclass(frozen=True, slots=True)
class InventoryRow:
    id: int
    item_id: int | None
    name: str
    qty: float
    unit: str
    location: str
    expiry: str | None
    min_qty: float
    updated: str

    @property
    def low(self) -> bool:
        return self.min_qty > 0 and self.qty < self.min_qty


@dataclass(frozen=True, slots=True)
class Area:
    id: int
    state: str
    district: str

    @property
    def label(self) -> str:
        return f"{self.district}, {self.state}" if self.district else f"{self.state} (whole state)"


@dataclass(frozen=True, slots=True)
class Rate:
    """One day's exchange rate: 1 ``base`` = ``rate`` ``quote``."""

    day: str
    base: str
    quote: str
    rate: float
    source: str


@dataclass(frozen=True, slots=True)
class Run:
    id: int
    kind: str
    started: str
    finished: str | None
    ok: bool | None
    checked: int
    changed: int
    errors: int
    message: str


@dataclass(frozen=True, slots=True)
class PcPrice:
    """The latest PriceCatcher price of one item at one premise."""

    item_code: int
    item_name: str
    unit: str
    premise_code: int
    premise: str
    chain: str
    district: str
    state: str
    day: str
    price: float


@dataclass(frozen=True, slots=True)
class VendorSpec:
    """A vendor to create (presets and the user's own)."""

    key: str
    name: str
    country: str
    adapter: str
    base_url: str
    outlet: str = ""
    can_search: bool = False
    preset: bool = False
    enabled: bool = True


class DatabaseError(RuntimeError):
    """A change the database refused (shown in the panel)."""


def _bool(value: object) -> bool | None:
    return None if value is None else bool(value)


def _vendor(row: sqlite3.Row) -> Vendor:
    return Vendor(
        id=row["id"],
        key=row["key"],
        name=row["name"],
        country=row["country"],
        currency=row["currency"],
        adapter=row["adapter"],
        base_url=row["base_url"],
        outlet=row["outlet"],
        postcode=row["postcode"],
        enabled=bool(row["enabled"]),
        preset=bool(row["preset"]),
        status=row["status"],
        status_reason=row["status_reason"],
        can_search=bool(row["can_search"]),
        last_checked=row["last_checked"],
    )


def _item(row: sqlite3.Row) -> Item:
    return Item(
        id=row["id"],
        name=row["name"],
        brand=row["brand"],
        size=row["size"],
        category=row["category"],
        target_price=row["target_price"],
        to_buy_qty=row["to_buy_qty"],
        notes=row["notes"],
        created=row["created"],
    )


def _offer(row: sqlite3.Row) -> Offer:
    return Offer(
        id=row["id"],
        item_id=row["item_id"],
        vendor_id=row["vendor_id"],
        url=row["url"],
        custom=bool(row["custom"]),
        external_id=row["external_id"],
        title=row["title"],
        price=row["price"],
        regular_price=row["regular_price"],
        currency=row["currency"],
        size=row["size"],
        unit_price=row["unit_price"],
        unit_label=row["unit_label"],
        in_stock=_bool(row["in_stock"]),
        valid=_bool(row["valid"]),
        status=row["status"],
        status_reason=row["status_reason"],
        parse_method=row["parse_method"],
        last_checked=row["last_checked"],
        last_changed=row["last_changed"],
        last_ok=row["last_ok"],
        next_check=row["next_check"],
        manual=bool(row["manual"]),
    )


def _inventory(row: sqlite3.Row) -> InventoryRow:
    return InventoryRow(
        id=row["id"],
        item_id=row["item_id"],
        name=row["name"],
        qty=row["qty"],
        unit=row["unit"],
        location=row["location"],
        expiry=row["expiry"],
        min_qty=row["min_qty"],
        updated=row["updated"],
    )


class Database:
    """The app's SQLite database."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path) if str(path) != ":memory:" else None
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(
            str(path), check_same_thread=False, isolation_level=None, timeout=30, detect_types=0
        )
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        try:
            self._conn.execute("PRAGMA foreign_keys = ON")
            if self.path is not None:
                self._conn.execute("PRAGMA journal_mode = WAL")
            self._conn.execute("PRAGMA synchronous = NORMAL")
            self._migrate()
        except BaseException:
            self._conn.close()
            raise

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        """One write transaction (rolled back when the block raises)."""

        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            self._conn.execute("COMMIT")

    def _rows(self, sql: str, params: Sequence[object] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return list(self._conn.execute(sql, params))

    def _one(self, sql: str, params: Sequence[object] = ()) -> sqlite3.Row | None:
        with self._lock:
            row: sqlite3.Row | None = self._conn.execute(sql, params).fetchone()
            return row

    def _migrate(self) -> None:
        version = int(self._conn.execute("PRAGMA user_version").fetchone()[0])
        if version > SCHEMA_VERSION:
            raise DatabaseError(
                f"The database was written by a newer version of this app (schema {version}); update the app"
            )
        if version < 1:
            self._conn.executescript(f"BEGIN; {_SCHEMA_V1} PRAGMA user_version = 1; COMMIT;")
        if version < 2:  # noqa: PLR2004 - schema version
            # manual: the price was entered by hand (a site that cannot be read); the schedule skips it.
            self._conn.executescript(
                "BEGIN; ALTER TABLE offers ADD COLUMN manual INTEGER NOT NULL DEFAULT 0; PRAGMA user_version = 2; COMMIT;"
            )
        if version < 3:  # noqa: PLR2004 - schema version
            # fx_rates: the daily exchange rate; prices take the currency of their store's country.
            self._conn.executescript(f"BEGIN; {_SCHEMA_V3} PRAGMA user_version = 3; COMMIT;")

    def checkpoint(self) -> None:
        with self._lock:
            self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    # -- meta ---------------------------------------------------------------------------------
    def meta_get(self, key: str) -> str | None:
        row = self._one("SELECT value FROM meta WHERE key = ?", (key,))
        return None if row is None else str(row["value"])

    def meta_set(self, key: str, value: str) -> None:
        with self.tx() as conn:
            conn.execute(
                "INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )

    # -- vendors --------------------------------------------------------------------------------
    def seed_vendors(self, specs: Sequence[VendorSpec]) -> None:
        """Add the presets that are missing (an existing preset keeps the user's changes)."""

        with self.tx() as conn:
            for spec in specs:
                conn.execute(
                    "INSERT INTO vendors (key, name, country, currency, adapter, base_url, outlet, enabled, preset, can_search)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(key) DO UPDATE SET"
                    " adapter = excluded.adapter, can_search = excluded.can_search",
                    (
                        spec.key,
                        spec.name,
                        spec.country,
                        CURRENCY[spec.country],
                        spec.adapter,
                        spec.base_url,
                        spec.outlet,
                        int(spec.enabled),
                        int(spec.preset),
                        int(spec.can_search),
                    ),
                )

    def vendors(self) -> list[Vendor]:
        return [_vendor(r) for r in self._rows("SELECT * FROM vendors ORDER BY country, preset DESC, name")]

    def vendor(self, vendor_id: int) -> Vendor | None:
        row = self._one("SELECT * FROM vendors WHERE id = ?", (vendor_id,))
        return None if row is None else _vendor(row)

    def vendor_by_key(self, key: str) -> Vendor | None:
        row = self._one("SELECT * FROM vendors WHERE key = ?", (key,))
        return None if row is None else _vendor(row)

    def add_vendor(self, spec: VendorSpec) -> int:
        try:
            with self.tx() as conn:
                cursor = conn.execute(
                    "INSERT INTO vendors (key, name, country, currency, adapter, base_url, outlet, can_search, preset)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0)",
                    (
                        spec.key,
                        spec.name,
                        spec.country,
                        CURRENCY[spec.country],
                        spec.adapter,
                        spec.base_url,
                        spec.outlet,
                        int(spec.can_search),
                    ),
                )
                return int(cursor.lastrowid or 0)
        except sqlite3.IntegrityError as err:
            raise DatabaseError("A vendor with that address already exists") from err

    def update_vendor(self, vendor_id: int, *, name: str, outlet: str, postcode: str, enabled: bool) -> None:
        with self.tx() as conn:
            conn.execute(
                "UPDATE vendors SET name = ?, outlet = ?, postcode = ?, enabled = ? WHERE id = ?",
                (name, outlet, postcode, int(enabled), vendor_id),
            )

    def set_vendor_country(self, vendor_id: int, country: str) -> None:
        """A custom vendor's country; its prices (and those already kept) take that country's currency."""

        if country not in CURRENCY:
            raise DatabaseError("Unknown country")
        with self.tx() as conn:
            conn.execute(
                "UPDATE vendors SET country = ?, currency = ? WHERE id = ? AND preset = 0",
                (country, CURRENCY[country], vendor_id),
            )
            conn.execute(
                "UPDATE offers SET currency = (SELECT currency FROM vendors WHERE id = ?) WHERE vendor_id = ?",
                (vendor_id, vendor_id),
            )

    def set_vendor_enabled(self, vendor_id: int, enabled: bool) -> None:
        with self.tx() as conn:
            conn.execute("UPDATE vendors SET enabled = ? WHERE id = ?", (int(enabled), vendor_id))

    def set_vendor_status(self, vendor_id: int, status: str, reason: str) -> None:
        with self.tx() as conn:
            conn.execute(
                "UPDATE vendors SET status = ?, status_reason = ?, last_checked = ? WHERE id = ?",
                (status, reason[:500], now_iso(), vendor_id),
            )

    def delete_vendor(self, vendor_id: int) -> None:
        vendor = self.vendor(vendor_id)
        if vendor is None:
            return
        if vendor.preset:
            raise DatabaseError("Built-in vendors cannot be deleted; switch them off instead")
        with self.tx() as conn:
            conn.execute("DELETE FROM vendors WHERE id = ?", (vendor_id,))

    # -- items (the tracking list) -------------------------------------------------------------------
    def items(self) -> list[Item]:
        return [_item(r) for r in self._rows("SELECT * FROM items ORDER BY name COLLATE NOCASE")]

    def item(self, item_id: int) -> Item | None:
        row = self._one("SELECT * FROM items WHERE id = ?", (item_id,))
        return None if row is None else _item(row)

    def add_item(  # noqa: PLR0913 - the item's fields
        self,
        name: str,
        *,
        brand: str = "",
        size: str = "",
        category: str = "",
        target_price: float | None = None,
        to_buy_qty: float = 0,
        notes: str = "",
    ) -> int:
        with self.tx() as conn:
            cursor = conn.execute(
                "INSERT INTO items (name, brand, size, category, target_price, to_buy_qty, notes, created)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (name, brand, size, category, target_price, to_buy_qty, notes, now_iso()),
            )
            return int(cursor.lastrowid or 0)

    def update_item(  # noqa: PLR0913 - the item's fields
        self,
        item_id: int,
        *,
        name: str,
        brand: str,
        size: str,
        category: str,
        target_price: float | None,
        to_buy_qty: float,
        notes: str,
    ) -> None:
        with self.tx() as conn:
            conn.execute(
                "UPDATE items SET name = ?, brand = ?, size = ?, category = ?, target_price = ?, to_buy_qty = ?,"
                " notes = ? WHERE id = ?",
                (name, brand, size, category, target_price, to_buy_qty, notes, item_id),
            )

    def set_to_buy(self, item_id: int, qty: float) -> None:
        with self.tx() as conn:
            conn.execute("UPDATE items SET to_buy_qty = ? WHERE id = ?", (max(qty, 0.0), item_id))

    def delete_item(self, item_id: int) -> None:
        with self.tx() as conn:
            conn.execute("DELETE FROM items WHERE id = ?", (item_id,))

    def search_items(self, query: str, limit: int = 50) -> list[Item]:
        like = f"%{query.strip()}%"
        return [
            _item(r)
            for r in self._rows(
                "SELECT * FROM items WHERE name LIKE ? OR brand LIKE ? ORDER BY name COLLATE NOCASE LIMIT ?",
                (like, like, limit),
            )
        ]

    # -- offers (product URLs per vendor) ------------------------------------------------------------------
    def offers(self, *, item_id: int | None = None, vendor_id: int | None = None) -> list[Offer]:
        sql = "SELECT * FROM offers"
        where: list[str] = []
        params: list[object] = []
        if item_id is not None:
            where.append("item_id = ?")
            params.append(item_id)
        if vendor_id is not None:
            where.append("vendor_id = ?")
            params.append(vendor_id)
        if where:
            sql += " WHERE " + " AND ".join(where)
        return [_offer(r) for r in self._rows(sql + " ORDER BY id", params)]

    def offer(self, offer_id: int) -> Offer | None:
        row = self._one("SELECT * FROM offers WHERE id = ?", (offer_id,))
        return None if row is None else _offer(row)

    def add_offer(  # noqa: PLR0913 - the offer's fields
        self,
        vendor_id: int,
        url: str,
        *,
        item_id: int | None = None,
        custom: bool = False,
        title: str = "",
        next_check: str | None = None,
    ) -> int:
        try:
            with self.tx() as conn:
                cursor = conn.execute(
                    "INSERT INTO offers (item_id, vendor_id, url, custom, title, next_check) VALUES (?, ?, ?, ?, ?, ?)",
                    (item_id, vendor_id, url, int(custom), title, next_check or now_iso()),
                )
                return int(cursor.lastrowid or 0)
        except sqlite3.IntegrityError as err:
            raise DatabaseError("That product URL is already tracked for this vendor") from err

    def update_offer(self, offer_id: int, *, url: str, item_id: int | None) -> None:
        try:
            with self.tx() as conn:
                conn.execute(
                    "UPDATE offers SET url = ?, item_id = ?, status = 'unchecked', next_check = ? WHERE id = ?",
                    (url, item_id, now_iso(), offer_id),
                )
        except sqlite3.IntegrityError as err:
            raise DatabaseError("That product URL is already tracked for this vendor") from err

    def link_offer(self, offer_id: int, item_id: int | None) -> None:
        with self.tx() as conn:
            conn.execute("UPDATE offers SET item_id = ? WHERE id = ?", (item_id, offer_id))

    def delete_offer(self, offer_id: int) -> None:
        with self.tx() as conn:
            conn.execute("DELETE FROM offers WHERE id = ?", (offer_id,))

    def set_manual_price(  # noqa: PLR0913 - what the user typed
        self,
        offer_id: int,
        *,
        price: float,
        regular_price: float | None,
        in_stock: bool,
        currency: str,
        at: str | None = None,
    ) -> None:
        """A price typed in by the user: valid, counted until it is older than the parse interval twice."""

        moment = at or now_iso()
        self.record_check(
            offer_id,
            status="ok",
            reason="Price entered by hand",
            valid=True,
            next_check="9999-12-31T00:00:00+00:00",
            price=price,
            regular_price=regular_price,
            currency=currency,
            in_stock=in_stock,
            method="manual",
            at=moment,
        )
        with self.tx() as conn:
            conn.execute("UPDATE offers SET manual = 1 WHERE id = ?", (offer_id,))

    def clear_manual(self, offer_id: int) -> None:
        with self.tx() as conn:
            conn.execute("UPDATE offers SET manual = 0 WHERE id = ?", (offer_id,))

    def due_offers(self, at: str, limit: int) -> list[Offer]:
        return [
            _offer(r)
            for r in self._rows(
                "SELECT o.* FROM offers o JOIN vendors v ON v.id = o.vendor_id"
                " WHERE v.enabled = 1 AND o.manual = 0 AND (o.next_check IS NULL OR o.next_check <= ?)"
                " ORDER BY o.next_check LIMIT ?",
                (at, limit),
            )
        ]

    def record_check(  # noqa: PLR0913 - what one check found
        self,
        offer_id: int,
        *,
        status: str,
        reason: str,
        valid: bool,
        next_check: str,
        title: str | None = None,
        price: float | None = None,
        regular_price: float | None = None,
        currency: str | None = None,
        size: str | None = None,
        unit_price: float | None = None,
        unit_label: str | None = None,
        in_stock: bool | None = None,
        external_id: str | None = None,
        method: str | None = None,
        at: str | None = None,
    ) -> bool:
        """Save one check (made at ``at``); returns True when the price changed (and then sets ``last_changed``)."""

        at = at or now_iso()
        with self.tx() as conn:
            row = conn.execute("SELECT price, regular_price FROM offers WHERE id = ?", (offer_id,)).fetchone()
            if row is None:
                return False
            changed = price is not None and (row["price"] != price or row["regular_price"] != regular_price)
            if price is None:
                conn.execute(
                    "UPDATE offers SET status = ?, status_reason = ?, valid = ?, last_checked = ?, next_check = ?"
                    " WHERE id = ?",
                    (status, reason[:500], int(valid), at, next_check, offer_id),
                )
                return False
            conn.execute(
                "UPDATE offers SET status = ?, status_reason = ?, valid = ?, last_checked = ?, next_check = ?,"
                " last_ok = ?, title = COALESCE(NULLIF(?, ''), title), price = ?, regular_price = ?,"
                " currency = COALESCE(NULLIF(?, ''), currency), size = COALESCE(NULLIF(?, ''), size),"
                " unit_price = ?, unit_label = COALESCE(?, unit_label), in_stock = ?,"
                " external_id = COALESCE(NULLIF(?, ''), external_id), parse_method = COALESCE(?, parse_method),"
                " last_changed = CASE WHEN ? THEN ? ELSE last_changed END WHERE id = ?",
                (
                    status,
                    reason[:500],
                    int(valid),
                    at,
                    next_check,
                    at,
                    title or "",
                    price,
                    regular_price,
                    currency or "",
                    size or "",
                    unit_price,
                    unit_label,
                    None if in_stock is None else int(in_stock),
                    external_id or "",
                    method,
                    int(changed),
                    at,
                    offer_id,
                ),
            )
            conn.execute(
                "INSERT INTO price_history (offer_id, day, price, regular_price) VALUES (?, ?, ?, ?)"
                " ON CONFLICT(offer_id, day) DO UPDATE SET price = excluded.price, regular_price = excluded.regular_price",
                (offer_id, at[:10], price, regular_price),
            )
            return changed

    def reschedule_all(self, spread: Sequence[tuple[int, str]]) -> None:
        with self.tx() as conn:
            conn.executemany("UPDATE offers SET next_check = ? WHERE id = ?", [(when, oid) for oid, when in spread])

    def history(self, offer_ids: Sequence[int], since_day: str) -> dict[int, list[tuple[str, float]]]:
        if not offer_ids:
            return {}
        marks = ",".join("?" for _ in offer_ids)
        out: dict[int, list[tuple[str, float]]] = {}
        for row in self._rows(
            f"SELECT offer_id, day, price FROM price_history WHERE offer_id IN ({marks}) AND day >= ? ORDER BY day",  # noqa: S608 - placeholders only
            [*offer_ids, since_day],
        ):
            out.setdefault(int(row["offer_id"]), []).append((str(row["day"]), float(row["price"])))
        return out

    def prune_history(self, before_day: str) -> int:
        with self.tx() as conn:
            gone = conn.execute("DELETE FROM price_history WHERE day < ?", (before_day,)).rowcount
            gone += conn.execute("DELETE FROM pc_prices WHERE day < ?", (before_day,)).rowcount
            conn.execute("DELETE FROM runs WHERE started < ?", (before_day,))
            return int(gone)

    # -- inventory ----------------------------------------------------------------------------------------
    def inventory(self) -> list[InventoryRow]:
        return [_inventory(r) for r in self._rows("SELECT * FROM inventory ORDER BY location, name COLLATE NOCASE")]

    def inventory_row(self, row_id: int) -> InventoryRow | None:
        row = self._one("SELECT * FROM inventory WHERE id = ?", (row_id,))
        return None if row is None else _inventory(row)

    def add_inventory(  # noqa: PLR0913 - the row's fields
        self,
        name: str,
        *,
        item_id: int | None,
        qty: float,
        unit: str,
        location: str,
        expiry: str | None,
        min_qty: float,
    ) -> int:
        with self.tx() as conn:
            cursor = conn.execute(
                "INSERT INTO inventory (item_id, name, qty, unit, location, expiry, min_qty, updated)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (item_id, name, qty, unit, location, expiry, min_qty, now_iso()),
            )
            return int(cursor.lastrowid or 0)

    def update_inventory(  # noqa: PLR0913 - the row's fields
        self,
        row_id: int,
        *,
        name: str,
        item_id: int | None,
        qty: float,
        unit: str,
        location: str,
        expiry: str | None,
        min_qty: float,
    ) -> None:
        with self.tx() as conn:
            conn.execute(
                "UPDATE inventory SET item_id = ?, name = ?, qty = ?, unit = ?, location = ?, expiry = ?, min_qty = ?,"
                " updated = ? WHERE id = ?",
                (item_id, name, qty, unit, location, expiry, min_qty, now_iso(), row_id),
            )

    def adjust_inventory(self, row_id: int, delta: float) -> None:
        with self.tx() as conn:
            conn.execute(
                "UPDATE inventory SET qty = MAX(qty + ?, 0), updated = ? WHERE id = ?", (delta, now_iso(), row_id)
            )

    def link_inventory(self, row_id: int, item_id: int) -> None:
        with self.tx() as conn:
            conn.execute("UPDATE inventory SET item_id = ? WHERE id = ?", (item_id, row_id))

    def delete_inventory(self, row_id: int) -> None:
        with self.tx() as conn:
            conn.execute("DELETE FROM inventory WHERE id = ?", (row_id,))

    # -- PriceCatcher --------------------------------------------------------------------------------------
    def areas(self) -> list[Area]:
        return [
            Area(r["id"], r["state"], r["district"]) for r in self._rows("SELECT * FROM areas ORDER BY state, district")
        ]

    def add_area(self, state: str, district: str) -> None:
        try:
            with self.tx() as conn:
                conn.execute("INSERT INTO areas (state, district) VALUES (?, ?)", (state, district))
        except sqlite3.IntegrityError as err:
            raise DatabaseError("That area is already chosen") from err

    def delete_area(self, area_id: int) -> None:
        with self.tx() as conn:
            conn.execute("DELETE FROM areas WHERE id = ?", (area_id,))

    def replace_premises(self, rows: Sequence[tuple[int, str, str, str, str, str, str]]) -> None:
        with self.tx() as conn:
            conn.execute("DELETE FROM pc_premises")
            conn.executemany(
                "INSERT INTO pc_premises (code, name, chain, premise_type, state, district, address)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                rows,
            )

    def replace_pc_items(self, rows: Sequence[tuple[int, str, str, str, str]]) -> None:
        with self.tx() as conn:
            conn.execute("DELETE FROM pc_items")
            conn.executemany(
                "INSERT INTO pc_items (code, name, unit, item_group, category) VALUES (?, ?, ?, ?, ?)", rows
            )

    def premise_count(self) -> int:
        row = self._one("SELECT COUNT(*) AS n FROM pc_premises")
        return int(row["n"]) if row else 0

    def states(self) -> list[str]:
        return [
            str(r["state"])
            for r in self._rows("SELECT DISTINCT state FROM pc_premises WHERE state != '' ORDER BY state")
        ]

    def districts(self, state: str = "") -> list[tuple[str, str]]:
        sql = "SELECT DISTINCT state, district FROM pc_premises WHERE district != ''"
        params: list[object] = []
        if state:
            sql += " AND state = ?"
            params.append(state)
        return [(str(r["state"]), str(r["district"])) for r in self._rows(sql + " ORDER BY state, district", params)]

    def premises_in_areas(self, premise_types: Sequence[str]) -> set[int]:
        """Premise codes of the wanted types inside any chosen area."""

        marks = ",".join("?" for _ in premise_types) or "''"
        rows = self._rows(
            "SELECT DISTINCT p.code FROM pc_premises p JOIN areas a ON a.state = p.state"  # noqa: S608 - placeholders only
            f" AND (a.district = '' OR a.district = p.district) WHERE p.premise_type IN ({marks})",
            list(premise_types),
        )
        return {int(r["code"]) for r in rows}

    def add_pc_prices(self, rows: Sequence[tuple[int, int, str, float]]) -> None:
        with self.tx() as conn:
            conn.executemany(
                "INSERT INTO pc_prices (item_code, premise_code, day, price) VALUES (?, ?, ?, ?)"
                " ON CONFLICT(item_code, premise_code, day) DO UPDATE SET price = excluded.price",
                rows,
            )

    def pc_price_count(self) -> int:
        row = self._one("SELECT COUNT(*) AS n FROM pc_prices")
        return int(row["n"]) if row else 0

    def search_pc_items(self, query: str, limit: int = 50) -> list[tuple[int, str, str, str]]:
        like = f"%{query.strip()}%"
        return [
            (int(r["code"]), str(r["name"]), str(r["unit"]), str(r["category"]))
            for r in self._rows(
                "SELECT code, name, unit, category FROM pc_items WHERE name LIKE ? OR category LIKE ?"
                " ORDER BY name LIMIT ?",
                (like, like, limit),
            )
        ]

    def pc_item_name(self, code: int) -> str:
        row = self._one("SELECT name, unit FROM pc_items WHERE code = ?", (code,))
        return f"{row['name']} ({row['unit']})" if row else str(code)

    def item_pc_links(self, item_id: int) -> list[int]:
        return [
            int(r["pc_item"]) for r in self._rows("SELECT pc_item FROM item_pc_links WHERE item_id = ?", (item_id,))
        ]

    def set_item_pc_link(self, item_id: int, pc_item: int | None) -> None:
        with self.tx() as conn:
            conn.execute("DELETE FROM item_pc_links WHERE item_id = ?", (item_id,))
            if pc_item is not None:
                conn.execute("INSERT INTO item_pc_links (item_id, pc_item) VALUES (?, ?)", (item_id, pc_item))

    def latest_pc_prices(self, item_codes: Sequence[int], premise_types: Sequence[str]) -> list[PcPrice]:
        """The newest price of each linked item at each premise in the chosen areas."""

        if not item_codes:
            return []
        codes = ",".join("?" for _ in item_codes)
        types = ",".join("?" for _ in premise_types) or "''"
        rows = self._rows(
            "SELECT pp.item_code, i.name AS item_name, i.unit, pp.premise_code, p.name AS premise, p.chain,"  # noqa: S608 - placeholders only
            " p.district, p.state, pp.day, pp.price FROM pc_prices pp"
            " JOIN (SELECT item_code, premise_code, MAX(day) AS day FROM pc_prices"
            f" WHERE item_code IN ({codes}) GROUP BY item_code, premise_code) last"
            " ON last.item_code = pp.item_code AND last.premise_code = pp.premise_code AND last.day = pp.day"
            " JOIN pc_premises p ON p.code = pp.premise_code"
            " JOIN pc_items i ON i.code = pp.item_code"
            " JOIN areas a ON a.state = p.state AND (a.district = '' OR a.district = p.district)"
            f" WHERE p.premise_type IN ({types})",
            [*item_codes, *premise_types],
        )
        return [
            PcPrice(
                item_code=int(r["item_code"]),
                item_name=str(r["item_name"]),
                unit=str(r["unit"]),
                premise_code=int(r["premise_code"]),
                premise=str(r["premise"]),
                chain=str(r["chain"]),
                district=str(r["district"]),
                state=str(r["state"]),
                day=str(r["day"]),
                price=float(r["price"]),
            )
            for r in rows
        ]

    # -- runs ------------------------------------------------------------------------------------------------
    def start_run(self, kind: str) -> int:
        with self.tx() as conn:
            cursor = conn.execute("INSERT INTO runs (kind, started) VALUES (?, ?)", (kind, now_iso()))
            return int(cursor.lastrowid or 0)

    def finish_run(  # noqa: PLR0913 - the run's outcome
        self, run_id: int, *, ok: bool, checked: int = 0, changed: int = 0, errors: int = 0, message: str = ""
    ) -> None:
        with self.tx() as conn:
            conn.execute(
                "UPDATE runs SET finished = ?, ok = ?, checked = ?, changed = ?, errors = ?, message = ? WHERE id = ?",
                (now_iso(), int(ok), checked, changed, errors, message[:500], run_id),
            )

    def last_run(self, kind: str) -> Run | None:
        row = self._one("SELECT * FROM runs WHERE kind = ? AND finished IS NOT NULL ORDER BY id DESC LIMIT 1", (kind,))
        return None if row is None else _run(row)

    def recent_runs(self, limit: int = 10) -> list[Run]:
        return [_run(r) for r in self._rows("SELECT * FROM runs ORDER BY id DESC LIMIT ?", (limit,))]

    # -- exchange rates ---------------------------------------------------------------------------------------
    def add_rate(self, rate: Rate) -> None:
        with self.tx() as conn:
            conn.execute(
                "INSERT INTO fx_rates (day, base, quote, rate, source, fetched) VALUES (?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(day, base, quote) DO UPDATE SET rate = excluded.rate, source = excluded.source,"
                " fetched = excluded.fetched",
                (rate.day, rate.base, rate.quote, rate.rate, rate.source, now_iso()),
            )

    def latest_rate(self, base: str = "SGD", quote: str = "MYR") -> Rate | None:
        row = self._one("SELECT * FROM fx_rates WHERE base = ? AND quote = ? ORDER BY day DESC LIMIT 1", (base, quote))
        return None if row is None else Rate(row["day"], row["base"], row["quote"], row["rate"], row["source"])

    def rates(self, since_day: str, base: str = "SGD", quote: str = "MYR") -> list[tuple[str, float]]:
        rows = self._rows(
            "SELECT day, rate FROM fx_rates WHERE base = ? AND quote = ? AND day >= ? ORDER BY day",
            (base, quote, since_day),
        )
        return [(str(r["day"]), float(r["rate"])) for r in rows]

    def prune_rates(self, before_day: str) -> None:
        with self.tx() as conn:
            conn.execute("DELETE FROM fx_rates WHERE day < ?", (before_day,))


def _run(row: sqlite3.Row) -> Run:
    return Run(
        id=row["id"],
        kind=row["kind"],
        started=row["started"],
        finished=row["finished"],
        ok=_bool(row["ok"]),
        checked=row["checked"],
        changed=row["changed"],
        errors=row["errors"],
        message=row["message"],
    )


def _checkpoint_main(argv: list[str]) -> int:
    """``--checkpoint``: fold the WAL into the database file (run before a backup)."""

    if argv[1:] != ["--checkpoint"]:
        sys.stderr.write("usage: db.py --checkpoint\n")
        return 2
    for path in (DATA_DB, SHARE_DB):
        if path.is_file():
            conn = sqlite3.connect(str(path), timeout=30)
            try:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            finally:
                conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(_checkpoint_main(sys.argv))
