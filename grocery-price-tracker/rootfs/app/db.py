"""The SQLite database: vendors, the tracking list, product URLs (offers), prices, home inventory.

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

SCHEMA_VERSION = 7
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


_SCHEMA_V5 = """
ALTER TABLE inventory ADD COLUMN barcode TEXT NOT NULL DEFAULT '';
CREATE TABLE stock_log (
  id INTEGER PRIMARY KEY,
  row_id INTEGER,
  name TEXT NOT NULL,
  at TEXT NOT NULL,
  delta REAL NOT NULL,
  qty_after REAL NOT NULL,
  reason TEXT NOT NULL DEFAULT ''
);
CREATE INDEX stock_log_at ON stock_log (at);
"""
_SCHEMA_V4 = """
DROP TABLE IF EXISTS item_pc_links;
DROP TABLE IF EXISTS pc_prices;
DROP TABLE IF EXISTS pc_items;
DROP TABLE IF EXISTS pc_premises;
DROP TABLE IF EXISTS areas;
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
    fails: int = 0  # failed checks in a row
    barcode: str = ""
    barcode_manual: bool = False  # typed by the user: a check does not overwrite it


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
    barcode: str = ""

    @property
    def low(self) -> bool:
        return self.min_qty > 0 and self.qty < self.min_qty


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
        fails=row["fails"],
        barcode=row["barcode"],
        barcode_manual=bool(row["barcode_manual"]),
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
        barcode=row["barcode"],
    )


@dataclass(frozen=True, slots=True)
class StockChange:
    """One line of the stock journal."""

    id: int
    name: str
    at: str
    delta: float
    qty_after: float
    reason: str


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
        if version < 4:  # noqa: PLR2004 - schema version
            # the KPDN PriceCatcher import was removed: drop its tables
            self._conn.executescript(f"BEGIN; {_SCHEMA_V4} PRAGMA user_version = 4; COMMIT;")
        if version < 5:  # noqa: PLR2004 - schema version
            # inventory barcodes and the stock journal (what was bought, used or corrected)
            self._conn.executescript(f"BEGIN; {_SCHEMA_V5} PRAGMA user_version = 5; COMMIT;")
        if version < 6:  # noqa: PLR2004 - schema version
            # fails: failed checks in a row, which spaces out the retries of a page that stays unreadable
            self._conn.executescript(
                "BEGIN; ALTER TABLE offers ADD COLUMN fails INTEGER NOT NULL DEFAULT 0; PRAGMA user_version = 6; COMMIT;"
            )

        if version < 7:  # noqa: PLR2004 - schema version
            # barcode: the product's UPC / EAN at this store (pages differ between countries)
            self._conn.executescript(
                "BEGIN; ALTER TABLE offers ADD COLUMN barcode TEXT NOT NULL DEFAULT '';"
                " ALTER TABLE offers ADD COLUMN barcode_manual INTEGER NOT NULL DEFAULT 0;"
                " PRAGMA user_version = 7; COMMIT;"
            )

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

    def retire_vendors(self, keys: Sequence[str]) -> None:
        """Remove withdrawn presets that nothing uses (a vendor with product URLs is kept, so no price is lost)."""

        with self.tx() as conn:
            for key in keys:
                conn.execute(
                    "DELETE FROM vendors WHERE key = ? AND preset = 1"
                    " AND NOT EXISTS (SELECT 1 FROM offers WHERE offers.vendor_id = vendors.id)",
                    (key,),
                )

    def purge_vendors(self, keys: Sequence[str]) -> None:
        """Remove withdrawn presets together with their product URLs and price history (they can no longer be read)."""

        with self.tx() as conn:
            for key in keys:
                conn.execute("DELETE FROM vendors WHERE key = ? AND preset = 1", (key,))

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
                    "UPDATE offers SET url = ?, item_id = ?, status = 'unchecked', fails = 0, next_check = ?,"
                    " barcode = CASE WHEN url = ? THEN barcode ELSE '' END,"
                    " barcode_manual = CASE WHEN url = ? THEN barcode_manual ELSE 0 END WHERE id = ?",
                    (url, item_id, now_iso(), url, url, offer_id),
                )
        except sqlite3.IntegrityError as err:
            raise DatabaseError("That product URL is already tracked for this vendor") from err

    def link_offer(self, offer_id: int, item_id: int | None) -> None:
        with self.tx() as conn:
            conn.execute("UPDATE offers SET item_id = ? WHERE id = ?", (item_id, offer_id))

    def set_barcode(self, offer_id: int, barcode: str) -> None:
        """The user's own barcode ("" hands the field back to the checks)."""

        with self.tx() as conn:
            conn.execute(
                "UPDATE offers SET barcode = ?, barcode_manual = ? WHERE id = ?",
                (barcode, int(bool(barcode)), offer_id),
            )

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
        barcode: str = "",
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
                    "UPDATE offers SET status = ?, status_reason = ?, valid = ?, last_checked = ?, next_check = ?,"
                    " fails = CASE WHEN ? = 'ok' THEN 0 ELSE fails + 1 END WHERE id = ?",
                    (status, reason[:500], int(valid), at, next_check, status, offer_id),
                )
                return False
            conn.execute(
                "UPDATE offers SET status = ?, status_reason = ?, valid = ?, last_checked = ?, next_check = ?,"
                " fails = 0, last_ok = ?, title = COALESCE(NULLIF(?, ''), title), price = ?, regular_price = ?,"
                " currency = COALESCE(NULLIF(?, ''), currency), size = COALESCE(NULLIF(?, ''), size),"
                " unit_price = ?, unit_label = COALESCE(?, unit_label), in_stock = ?,"
                " external_id = COALESCE(NULLIF(?, ''), external_id), parse_method = COALESCE(?, parse_method),"
                " barcode = CASE WHEN barcode_manual THEN barcode ELSE COALESCE(NULLIF(?, ''), barcode) END,"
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
                    barcode,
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
            conn.execute("DELETE FROM runs WHERE started < ?", (before_day,))
            conn.execute("DELETE FROM stock_log WHERE at < ?", (before_day,))
            return int(gone)

    # -- inventory ----------------------------------------------------------------------------------------
    def inventory(self) -> list[InventoryRow]:
        return [_inventory(r) for r in self._rows("SELECT * FROM inventory ORDER BY location, name COLLATE NOCASE")]

    def inventory_row(self, row_id: int) -> InventoryRow | None:
        row = self._one("SELECT * FROM inventory WHERE id = ?", (row_id,))
        return None if row is None else _inventory(row)

    def _log_stock(  # noqa: PLR0913, PLR0917 - one journal line
        self, conn: sqlite3.Connection, row_id: int | None, name: str, delta: float, after: float, reason: str
    ) -> None:
        conn.execute(
            "INSERT INTO stock_log (row_id, name, at, delta, qty_after, reason) VALUES (?, ?, ?, ?, ?, ?)",
            (row_id, name, now_iso(), round(delta, 3), round(after, 3), reason),
        )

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
        barcode: str = "",
    ) -> int:
        with self.tx() as conn:
            cursor = conn.execute(
                "INSERT INTO inventory (item_id, name, qty, unit, location, expiry, min_qty, updated, barcode)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (item_id, name, qty, unit, location, expiry, min_qty, now_iso(), barcode),
            )
            row_id = int(cursor.lastrowid or 0)
            if qty:
                self._log_stock(conn, row_id, name, qty, qty, "added to the inventory")
            return row_id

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
        barcode: str = "",
    ) -> None:
        with self.tx() as conn:
            before = conn.execute("SELECT qty FROM inventory WHERE id = ?", (row_id,)).fetchone()
            conn.execute(
                "UPDATE inventory SET item_id = ?, name = ?, qty = ?, unit = ?, location = ?, expiry = ?, min_qty = ?,"
                " updated = ?, barcode = ? WHERE id = ?",
                (item_id, name, qty, unit, location, expiry, min_qty, now_iso(), barcode, row_id),
            )
            if before is not None and before["qty"] != qty:
                self._log_stock(conn, row_id, name, qty - before["qty"], qty, "corrected")

    def adjust_inventory(self, row_id: int, delta: float, *, reason: str = "", expiry: str | None = None) -> float:
        """Add (positive) or use (negative) stock; the journal records what really changed. Returns the change.

        ``expiry`` is the best-before date of what was bought: it replaces an empty date, and otherwise the
        earlier of the two is kept (the oldest stock goes first).
        """

        with self.tx() as conn:
            row = conn.execute("SELECT name, qty, expiry FROM inventory WHERE id = ?", (row_id,)).fetchone()
            if row is None:
                return 0.0
            after = max(row["qty"] + delta, 0.0)
            kept = row["expiry"]
            if expiry and delta > 0:
                kept = expiry if not kept or row["qty"] <= 0 else min(kept, expiry)
            conn.execute(
                "UPDATE inventory SET qty = ?, expiry = ?, updated = ? WHERE id = ?", (after, kept, now_iso(), row_id)
            )
            change = after - row["qty"]
            if change:
                self._log_stock(
                    conn, row_id, row["name"], change, after, reason or ("bought" if change > 0 else "used")
                )
            return float(change)

    def stock_log(self, limit: int = 40) -> list[StockChange]:
        return [
            StockChange(r["id"], r["name"], r["at"], r["delta"], r["qty_after"], r["reason"])
            for r in self._rows("SELECT * FROM stock_log ORDER BY id DESC LIMIT ?", (limit,))
        ]

    def link_inventory(self, row_id: int, item_id: int) -> None:
        with self.tx() as conn:
            conn.execute("UPDATE inventory SET item_id = ? WHERE id = ?", (item_id, row_id))

    def delete_inventory(self, row_id: int) -> None:
        with self.tx() as conn:
            row = conn.execute("SELECT name, qty FROM inventory WHERE id = ?", (row_id,)).fetchone()
            conn.execute("DELETE FROM inventory WHERE id = ?", (row_id,))
            if row is not None and row["qty"]:
                self._log_stock(conn, None, row["name"], -row["qty"], 0.0, "removed from the inventory")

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
