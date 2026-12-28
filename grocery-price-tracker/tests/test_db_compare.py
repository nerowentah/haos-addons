"""The SQLite layer (CRUD, cascades, history) and the cheapest view built on it."""

from __future__ import annotations

import datetime as dt
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "rootfs" / "app"))

import compare
import db as db_mod
from helpers import NOW, memory_db
from vendors import PRESETS


def iso(moment: dt.datetime) -> str:
    return moment.replace(microsecond=0).isoformat()


class DatabaseTest(unittest.TestCase):
    def setUp(self) -> None:
        self.db = memory_db()
        self.addCleanup(self.db.close)
        self.db.seed_vendors(PRESETS)
        self.vendors = {v.key: v for v in self.db.vendors()}

    def test_presets_are_seeded_once_and_keep_user_changes(self) -> None:
        lotus = self.vendors["lotuss"]
        self.db.update_vendor(lotus.id, name="My Lotus's", outlet="", postcode="50000", enabled=False)
        self.db.seed_vendors(PRESETS)
        again = self.db.vendor(lotus.id)
        assert again is not None
        self.assertEqual((again.name, again.postcode, again.enabled), ("My Lotus's", "50000", False))
        self.assertEqual(len(self.db.vendors()), len(PRESETS))

    def test_withdrawn_presets_go_unless_they_have_product_urls(self) -> None:
        for key, name in (("old-a", "Old A"), ("old-b", "Old B")):
            self.db.seed_vendors(
                [db_mod.VendorSpec(key, name, "MY", "productpage", f"https://{key}.example", preset=True)]
            )
        old_b = next(v for v in self.db.vendors() if v.key == "old-b")
        self.db.add_offer(old_b.id, "https://old-b.example/p/1")
        self.db.retire_vendors(["old-a", "old-b", "lotuss-not-listed"])
        keys = {v.key for v in self.db.vendors()}
        self.assertNotIn("old-a", keys)
        self.assertIn("old-b", keys)  # its URLs keep it

    def test_purged_presets_go_with_their_product_urls(self) -> None:
        self.db.seed_vendors(
            [db_mod.VendorSpec("gone", "Gone", "SG", "productpage", "https://gone.example", preset=True)]
        )
        gone = next(v for v in self.db.vendors() if v.key == "gone")
        offer = self.db.add_offer(gone.id, "https://gone.example/p/1")
        self.db.purge_vendors(["gone", "fairprice-not-this"])
        self.assertNotIn("gone", {v.key for v in self.db.vendors()})
        self.assertIsNone(self.db.offer(offer))
        self.assertIn("fairprice", {v.key for v in self.db.vendors()})

    def test_presets_cannot_be_deleted_custom_vendors_can(self) -> None:
        with self.assertRaises(db_mod.DatabaseError):
            self.db.delete_vendor(self.vendors["fairprice"].id)
        custom = self.db.add_vendor(
            db_mod.VendorSpec("custom-shop", "Shop", "MY", "productpage", "https://shop.example")
        )
        offer = self.db.add_offer(custom, "https://shop.example/p/1")
        self.db.delete_vendor(custom)
        self.assertIsNone(self.db.offer(offer))  # its offers go with it

    def test_item_crud_and_offers_survive_unlinked(self) -> None:
        item = self.db.add_item("Fresh milk 1L", brand="Example", target_price=6.5)
        offer = self.db.add_offer(self.vendors["cold-storage"].id, "https://coldstorage.com.sg/product/x", item_id=item)
        self.db.update_item(
            item, name="Milk", brand="", size="1L", category="Dairy", target_price=None, to_buy_qty=2, notes=""
        )
        saved = self.db.item(item)
        assert saved is not None
        self.assertEqual((saved.name, saved.size, saved.to_buy_qty, saved.target_price), ("Milk", "1L", 2, None))
        self.db.delete_item(item)
        kept = self.db.offer(offer)
        assert kept is not None
        self.assertIsNone(kept.item_id)

    def test_duplicate_urls_are_refused(self) -> None:
        vendor = self.vendors["cold-storage"].id
        self.db.add_offer(vendor, "https://coldstorage.com.sg/product/x")
        with self.assertRaises(db_mod.DatabaseError):
            self.db.add_offer(vendor, "https://coldstorage.com.sg/product/x")

    def test_record_check_tracks_changes_and_history(self) -> None:
        offer = self.db.add_offer(self.vendors["cold-storage"].id, "https://coldstorage.com.sg/product/x")
        first = self.db.record_check(offer, status="ok", reason="", valid=True, next_check="2026-03-17", price=5.0)
        again = self.db.record_check(offer, status="ok", reason="", valid=True, next_check="2026-03-24", price=5.0)
        failed = self.db.record_check(offer, status="gone", reason="404", valid=False, next_check="2026-03-25")
        saved = self.db.offer(offer)
        assert saved is not None
        self.assertEqual((first, again, failed), (True, False, False))
        self.assertEqual((saved.price, saved.valid, saved.status), (5.0, False, "gone"))  # the last good price stays
        self.assertEqual(len(self.db.history([offer], "2000-01-01")[offer]), 1)

    def test_inventory_adjust_never_goes_below_zero(self) -> None:
        row = self.db.add_inventory("Eggs", item_id=None, qty=1, unit="pcs", location="Fridge", expiry=None, min_qty=6)
        self.db.adjust_inventory(row, -5)
        saved = self.db.inventory_row(row)
        assert saved is not None
        self.assertEqual(saved.qty, 0)
        self.assertTrue(saved.low)

    def test_a_newer_schema_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "prices.db"
            first = db_mod.Database(path)
            first._conn.execute("PRAGMA user_version = 99")
            first.close()
            with self.assertRaises(db_mod.DatabaseError):
                db_mod.Database(path)


class MigrationTest(unittest.TestCase):
    def test_a_version_1_database_gets_the_manual_column(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "prices.db"
            conn = sqlite3.connect(path)
            conn.executescript(f"BEGIN; {db_mod._SCHEMA_V1} PRAGMA user_version = 1; COMMIT;")
            conn.execute(
                "INSERT INTO vendors (key, name, country, currency, adapter, base_url) VALUES ('x', 'X', 'MY', 'MYR', 'productpage', 'https://x.example')"
            )
            conn.execute("INSERT INTO offers (vendor_id, url) VALUES (1, 'https://x.example/p')")
            conn.commit()
            conn.close()
            upgraded = db_mod.Database(path)
            try:
                self.assertFalse(upgraded.offers()[0].manual)
                self.assertEqual(upgraded._conn.execute("PRAGMA user_version").fetchone()[0], db_mod.SCHEMA_VERSION)
            finally:
                upgraded.close()

    def test_version_3_puts_every_price_in_its_stores_currency(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "prices.db"
            conn = sqlite3.connect(path)
            conn.executescript(f"BEGIN; {db_mod._SCHEMA_V1} PRAGMA user_version = 1; COMMIT;")
            conn.execute(
                "INSERT INTO vendors (key, name, country, currency, adapter, base_url)"
                " VALUES ('jaya', 'Jaya', 'MY', 'MYR', 'shopify', 'https://jaya.example')"
            )
            conn.execute(
                "INSERT INTO offers (vendor_id, url, price, currency) VALUES (1, 'https://jaya.example/p', 7.49, 'SGD')"
            )
            conn.commit()
            conn.close()
            upgraded = db_mod.Database(path)
            try:
                self.assertEqual(upgraded.offers()[0].currency, "MYR")
                self.assertIsNone(upgraded.latest_rate())
            finally:
                upgraded.close()

    def test_a_version_6_database_gets_the_barcode_columns(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "prices.db"
            first = db_mod.Database(path)
            first._conn.executescript(
                "BEGIN; ALTER TABLE offers DROP COLUMN barcode; ALTER TABLE offers DROP COLUMN barcode_manual;"
                " PRAGMA user_version = 6; COMMIT;"
            )
            first.close()
            upgraded = db_mod.Database(path)
            try:
                columns = {row[1] for row in upgraded._conn.execute("PRAGMA table_info(offers)")}
                self.assertLessEqual({"barcode", "barcode_manual"}, columns)
            finally:
                upgraded.close()


class CompareTest(unittest.TestCase):
    def setUp(self) -> None:
        self.db = memory_db()
        self.addCleanup(self.db.close)
        self.db.seed_vendors(PRESETS)
        self.v = {v.key: v for v in self.db.vendors()}
        self.milk = self.db.add_item("Milk", to_buy_qty=2)
        self.rice = self.db.add_item("Rice")
        recent = iso(NOW - dt.timedelta(days=1))
        for key, url, price, item in (
            ("village-grocer", "https://www.bites.com.my/products/milk", 7.99, self.milk),
            ("jaya-grocer", "https://www.jayagrocer.com/products/milk", 7.49, self.milk),
            ("cold-storage", "https://coldstorage.com.sg/product/milk", 3.10, self.milk),
            ("jaya-grocer", "https://www.jayagrocer.com/products/rice", 30.0, self.rice),
        ):
            offer = self.db.add_offer(self.v[key].id, url, item_id=item)
            self.db.record_check(
                offer, status="ok", reason="", valid=True, next_check=recent, price=price, currency=self.v[key].currency
            )
            with self.db.tx() as conn:  # the check happened "yesterday"
                conn.execute("UPDATE offers SET last_ok = ? WHERE id = ?", (recent, offer))

    def build(self) -> list[compare.ItemPrices]:
        return compare.build(
            self.db.items(), self.db.offers(), self.db.vendors(), self.db.inventory(), parse_days=7, now=NOW
        )

    def test_cheapest_per_currency(self) -> None:
        milk = next(p for p in self.build() if p.item.id == self.milk)
        best_my = milk.best("MYR")
        best_sg = milk.best("SGD")
        assert best_my is not None and best_sg is not None
        self.assertEqual((best_my.store, best_my.price), ("Jaya Grocer", 7.49))
        self.assertEqual(best_sg.price, 3.10)  # never compared with ringgit

    def test_packs_of_different_sizes_are_ranked_by_unit_price(self) -> None:
        with self.db.tx() as conn:
            for suffix, size, unit in (
                ("bites.com.my/products/milk", "2L", 4.0),
                ("grocer.com/products/milk", "1L", 7.49),
            ):
                conn.execute(
                    "UPDATE offers SET size = ?, unit_price = ?, unit_label = 'L' WHERE url LIKE ?",
                    (size, unit, f"%{suffix}"),
                )
            conn.execute("UPDATE offers SET size = '1L', unit_price = 3.1, unit_label = 'L' WHERE url LIKE '%.sg/%'")
        milk = next(p for p in self.build() if p.item.id == self.milk)
        self.assertTrue(milk.by_unit and milk.sizes_differ)
        best = milk.best_value(None, "MYR")
        assert best is not None
        self.assertEqual((best.store, best.size), ("Village Grocer (Bites)", "2 L"))  # dearer pack, cheaper litre

    def test_an_unknown_size_falls_back_to_the_pack_price(self) -> None:
        milk = next(p for p in self.build() if p.item.id == self.milk)
        self.assertFalse(milk.by_unit)
        best = milk.best_value(None, "MYR")
        assert best is not None
        self.assertEqual(best.price, 7.49)

    def test_stale_out_of_stock_and_failed_offers_are_not_ranked(self) -> None:
        jaya_milk = next(o for o in self.db.offers() if o.url.endswith("jayagrocer.com/products/milk"))
        with self.db.tx() as conn:
            conn.execute("UPDATE offers SET in_stock = 0 WHERE id = ?", (jaya_milk.id,))
        milk = next(p for p in self.build() if p.item.id == self.milk)
        best = milk.best("MYR")
        assert best is not None
        self.assertEqual(best.store, "Village Grocer (Bites)")
        with self.db.tx() as conn:
            conn.execute("UPDATE offers SET last_ok = ?", (iso(NOW - dt.timedelta(days=30)),))
        self.assertIsNone(next(p for p in self.build() if p.item.id == self.milk).best("MYR"))

    def test_inventory_shortfall_adds_to_what_is_needed(self) -> None:
        self.db.add_inventory(
            "Rice bag", item_id=self.rice, qty=1, unit="bag", location="Pantry", expiry=None, min_qty=3
        )
        rice = next(p for p in self.build() if p.item.id == self.rice)
        self.assertEqual(rice.need, 2)

    def test_baskets_split_and_single_store(self) -> None:
        self.db.set_to_buy(self.rice, 1)
        baskets = {b.currency: b for b in compare.baskets(self.build())}
        myr = baskets["MYR"]
        self.assertEqual(myr.split_total, round(7.49 * 2 + 30.0, 2))
        self.assertEqual(myr.single[0].store, "Jaya Grocer")  # has both items
        self.assertEqual(myr.single[0].missing, ())
        village = next(s for s in myr.single if s.store.startswith("Village"))
        self.assertEqual(village.missing, ("Rice",))


if __name__ == "__main__":
    unittest.main()
