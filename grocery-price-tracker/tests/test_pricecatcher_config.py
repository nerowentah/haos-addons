"""PriceCatcher import (streamed, filtered by area and premise type, ETag skip) and the options."""

from __future__ import annotations

import datetime as dt
import io
import sys
import unittest
import urllib.error
from collections.abc import Iterator
from contextlib import contextmanager
from email.message import Message
from pathlib import Path
from typing import IO

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "rootfs" / "app"))

import config
import pricecatcher
from helpers import FakeTransport, memory_db, polite

PREMISES = (
    "premise_code,premise,address,premise_type,state,district\r\n"
    "1,LOTUS'S EXAMPLE,1 Jalan Contoh,Hypermarket,Selangor,Petaling\r\n"
    "2,PASARAYA CONTOH,2 Jalan Contoh,Pasar Raya / Supermarket,Selangor,Petaling\r\n"
    "3,KEDAI RUNCIT CONTOH,3 Jalan Contoh,Kedai Runcit,Selangor,Petaling\r\n"
    "4,AEON BIG EXAMPLE,4 Jalan Contoh,Hypermarket,Johor,Johor Bahru\r\n"
)
ITEMS = (
    "item_code,item,unit,item_group,item_category\n"
    "1,AYAM BERSIH - STANDARD,1kg,BARANGAN SEGAR,AYAM\n"
    "2,SUSU SEGAR,1L,SUSU DAN BARANGAN BAYI,SUSU\n"
)
PRICES = (
    "date,premise_code,item_code,price\n"
    "2026-03-01,1,1,9.90\n"
    "2026-03-02,1,1,9.50\n"
    "2026-03-02,2,1,10.20\n"
    "2026-03-02,3,1,8.00\n"  # a sundry shop: not kept
    "2026-03-02,4,2,7.10\n"  # another state: not kept
    "2026-03-02,2,2,bad\n"
)


class FakeStream(io.BytesIO):
    def __init__(self, data: bytes, etag: str = "") -> None:
        super().__init__(data)
        self.headers = Message()
        if etag:
            self.headers["ETag"] = etag


class Opener:
    def __init__(self) -> None:
        self.files = {
            f"{pricecatcher.BASE}/lookup_premise.csv": PREMISES,
            f"{pricecatcher.BASE}/lookup_item.csv": ITEMS,
            f"{pricecatcher.BASE}/pricecatcher_2026-03.csv": PRICES,
        }
        self.etag = '"v1"'
        self.calls: list[tuple[str, dict[str, str]]] = []

    @contextmanager
    def __call__(self, url: str, headers: dict[str, str]) -> Iterator[IO[bytes]]:
        self.calls.append((url, headers))
        if url not in self.files:
            raise urllib.error.HTTPError(url, 404, "Not Found", Message(), None)
        if headers.get("If-None-Match") == self.etag:
            raise urllib.error.HTTPError(url, 304, "Not Modified", Message(), None)
        yield FakeStream(self.files[url].encode("utf-8"), self.etag)


class PriceCatcherTest(unittest.TestCase):
    def setUp(self) -> None:
        self.db = memory_db()
        self.addCleanup(self.db.close)
        self.opener = Opener()
        self.today = dt.date(2026, 3, 10)
        self.pc = pricecatcher.PriceCatcher(
            self.db, polite(FakeTransport()), opener=self.opener, today=lambda: self.today
        )

    def test_nothing_is_imported_before_an_area_is_chosen(self) -> None:
        result = self.pc.sync()
        self.assertEqual(result.rows, 0)
        self.assertIn("Choose", result.message)
        self.assertEqual(self.db.premise_count(), 4)  # the lookups are there for the area picker

    def test_only_supermarkets_in_the_chosen_areas_are_kept(self) -> None:
        self.pc.refresh_lookups()
        self.db.add_area("Selangor", "Petaling")
        result = self.pc.sync()
        self.assertEqual(result.rows, 3)
        item = self.db.add_item("Chicken")
        self.db.set_item_pc_link(item, 1)
        latest = {(p.premise_code, p.day, p.price) for p in self.db.latest_pc_prices([1], pricecatcher.PREMISE_TYPES)}
        self.assertEqual(latest, {(1, "2026-03-02", 9.5), (2, "2026-03-02", 10.2)})
        chains = {p.premise_code: p.chain for p in self.db.latest_pc_prices([1], pricecatcher.PREMISE_TYPES)}
        self.assertEqual(chains[1], "Lotus's")

    def test_an_unchanged_file_is_not_read_again(self) -> None:
        self.db.add_area("Selangor", "")
        self.pc.sync()
        again = self.pc.sync()
        self.assertTrue(again.skipped)
        self.assertEqual(self.opener.calls[-1][1].get("If-None-Match"), '"v1"')

    def test_early_in_the_month_the_previous_file_is_used(self) -> None:
        self.opener.files[f"{pricecatcher.BASE}/pricecatcher_2026-02.csv"] = PRICES
        self.today = dt.date(2026, 4, 1)
        self.pc.refresh_lookups()
        self.db.add_area("Selangor", "Petaling")
        result = self.pc.sync()
        self.assertEqual(result.month, "2026-03")

    def test_a_missing_column_is_a_clear_error(self) -> None:
        self.opener.files[f"{pricecatcher.BASE}/pricecatcher_2026-03.csv"] = "day,premise,item,cost\n"
        self.db.add_area("Selangor", "")
        with self.assertRaises(pricecatcher.PriceCatcherError):
            self.pc.sync()

    def test_chain_names(self) -> None:
        self.assertEqual(pricecatcher.chain_of("LOTUSS KLANG"), "Lotus's")
        self.assertEqual(pricecatcher.chain_of("AEON BIG MID VALLEY"), "AEON BIG")
        self.assertEqual(pricecatcher.chain_of("Kedai Example"), "")


class ConfigTest(unittest.TestCase):
    def test_defaults(self) -> None:
        parsed = config.load_config({})
        self.assertEqual((parsed.price_parse_days, parsed.db_path), (7, config.DATA_DB))
        self.assertEqual(parsed.postcode("MY"), "")

    def test_postcodes_and_location(self) -> None:
        parsed = config.load_config({"postcode_my": "50000", "postcode_sg": "018956", "db_location": "share"})
        self.assertEqual(
            (parsed.postcode("MY"), parsed.postcode("SG"), parsed.db_path), ("50000", "018956", config.SHARE_DB)
        )

    def test_bad_values_are_errors(self) -> None:
        bad: tuple[dict[str, object], ...] = (
            {"postcode_my": "5000"},
            {"postcode_sg": "12345"},
            {"price_parse_days": 0},
            {"price_parse_days": True},
            {"db_location": "media"},
            {"pricecatcher": "yes"},
        )
        for raw in bad:
            with self.subTest(raw=raw), self.assertRaises(config.ConfigError):
                config.load_config(raw)


if __name__ == "__main__":
    unittest.main()
