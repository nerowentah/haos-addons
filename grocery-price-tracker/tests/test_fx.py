"""The daily exchange rate: three sources in order, honest failures, and conversion both ways."""

from __future__ import annotations

import datetime as dt
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "rootfs" / "app"))

import compare
import fx
from db import Item
from helpers import FakeTransport, fixture, memory_db, polite

TODAY = dt.date(2026, 3, 2)


def row(store: str, currency: str, price: float) -> compare.PriceRow:
    return compare.PriceRow(f"v:{store}", store, "online", currency, price, None, None, "", "", True, "", True)


class SourcesTest(unittest.TestCase):
    def test_each_source_is_parsed(self) -> None:
        self.assertEqual(fx.parse_erapi(fixture("erapi_sgd.json"), TODAY).rate, 3.194713)
        frank = fx.parse_frankfurter(fixture("frankfurter.json"), TODAY)
        self.assertEqual((frank.rate, frank.day, frank.source), (3.1963, "2026-02-27", "ECB"))
        bnm = fx.parse_bnm(fixture("bnm_sgd.json"), TODAY)
        self.assertEqual((bnm.rate, bnm.day), (3.1948, "2026-03-02"))
        no_middle = '{"data":{"currency_code":"SGD","unit":1,"rate":{"date":"2026-03-02","buying_rate":3.1,"selling_rate":3.3,"middle_rate":null}}}'
        self.assertAlmostEqual(fx.parse_bnm(no_middle, TODAY).rate, 3.2)

    def test_a_silly_rate_is_refused(self) -> None:
        with self.assertRaises(fx.FxError):
            fx.parse_frankfurter('{"base":"SGD","date":"2026-03-02","rates":{"MYR":320}}', TODAY)

    def test_the_next_source_is_tried_and_the_rate_kept(self) -> None:
        transport = FakeTransport()
        transport.add(fx.ERAPI_URL, "", status=500)
        transport.add(fx.FRANKFURTER_URL, fixture("frankfurter.json"))
        db = memory_db()
        self.addCleanup(db.close)
        message = fx.update(db, polite(transport), TODAY)
        self.assertIn("RM 3.1963", message)
        self.assertIn("skipped ExchangeRate-API", message)
        rates = fx.current(db)
        assert rates is not None
        self.assertEqual((rates.sgd_myr, rates.source), (3.1963, "ECB"))

    def test_a_challenge_page_is_a_failure_not_something_to_get_past(self) -> None:
        transport = FakeTransport()
        transport.add(fx.ERAPI_URL, "", status=500)
        transport.add(fx.FRANKFURTER_URL, "", status=500)
        transport.add(fx.BNM_URL, fixture("bot_wall.html"), status=403)
        db = memory_db()
        self.addCleanup(db.close)
        with self.assertRaises(fx.FxError) as caught:
            fx.update(db, polite(transport), TODAY)
        self.assertIn("this app does not try to get past it", str(caught.exception))
        self.assertEqual(transport.urls().count(fx.BNM_URL), 1)  # asked once, no tricks
        self.assertIsNone(fx.current(db))


class ConversionTest(unittest.TestCase):
    def test_both_ways(self) -> None:
        rates = fx.Rates(3.2, "2026-03-02")
        self.assertEqual(rates.convert(10, "SGD", "MYR"), 32)
        self.assertEqual(rates.convert(32, "MYR", "SGD"), 10)
        self.assertEqual(rates.convert(5, "MYR", "MYR"), 5)
        self.assertIsNone(rates.convert(5, "USD", "MYR"))

    def test_stale_after_three_days(self) -> None:
        rates = fx.Rates(3.2, "2026-03-02")
        self.assertFalse(rates.stale(dt.date(2026, 3, 5)))
        self.assertTrue(rates.stale(dt.date(2026, 3, 6)))

    def test_the_cheapest_anywhere(self) -> None:
        item = Item(1, "Soap", "", "", "", None, 2, "", "")
        entry = compare.ItemPrices(item, 2, [row("jaya", "MYR", 9.9), row("venus", "SGD", 2.85)])
        rates = fx.Rates(3.2, "2026-03-02")
        best = entry.best_anywhere(rates, "MYR")
        assert best is not None
        self.assertEqual((best[0].store, best[1]), ("venus", 9.12))
        in_sgd = entry.best_anywhere(rates, "SGD")
        assert in_sgd is not None
        self.assertEqual((in_sgd[0].store, in_sgd[1]), ("venus", 2.85))
        self.assertEqual(compare.anywhere_total([entry], rates, "MYR"), (18.24, 1))
        # without a rate only prices already in the display currency count
        none = entry.best_anywhere(None, "MYR")
        assert none is not None
        self.assertEqual(none[0].store, "jaya")


if __name__ == "__main__":
    unittest.main()
