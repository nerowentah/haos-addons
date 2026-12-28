"""Checks: validity states, the 7-day schedule, price-drop notices, pasted URLs and each store's currency."""

from __future__ import annotations

import datetime as dt
import random
import sys
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "rootfs" / "app"))

import checker
import net
from db import Offer, Vendor
from helpers import NOW, Clock, FakeTransport, fixture, memory_db, polite
from structured import ParseError, ProductData
from vendors import PRESETS, Health


class FakeAdapter:
    """Answers what the test says, per URL."""

    def __init__(self) -> None:
        self.answers: dict[str, ProductData | Exception] = {}
        self.health = Health("ok", "fine")

    def search(self, client: net.Polite, vendor: Vendor, query: str) -> list[ProductData]:
        del client, vendor, query
        return []

    def fetch(self, client: net.Polite, vendor: Vendor, url: str) -> ProductData:
        del client, vendor
        answer = self.answers[url]
        if isinstance(answer, Exception):
            raise answer
        return answer

    def probe(self, client: net.Polite, vendor: Vendor) -> Health:
        del client, vendor
        return self.health


class CheckerTest(unittest.TestCase):
    def setUp(self) -> None:
        self.db = memory_db()
        self.addCleanup(self.db.close)
        self.db.seed_vendors(PRESETS)
        self.vendor = next(v for v in self.db.vendors() if v.key == "cold-storage")
        self.adapter = FakeAdapter()
        self.sent: list[tuple[str, str]] = []
        self.now = NOW
        self.checker = checker.Checker(
            self.db,
            polite(FakeTransport()),
            parse_days=lambda: 7,
            notify_drop=lambda title, message: self.sent.append((title, message)),
            clock=lambda: self.now,
            rng=random.Random(1),  # noqa: S311 - scheduling jitter
            adapter_for=lambda _vendor: self.adapter,
        )
        self.url = "https://coldstorage.com.sg/product/milk-1l"
        self.item = self.db.add_item("Milk", target_price=5.0)
        self.offer = self.db.add_offer(self.vendor.id, self.url, item_id=self.item, next_check=NOW.isoformat())

    def check(self) -> checker.CheckResult:
        offer = self.db.offer(self.offer)
        assert offer is not None
        return self.checker.check_offer(offer, self.vendor)

    def saved(self) -> Offer:
        offer = self.db.offer(self.offer)
        assert offer is not None
        return offer

    def test_a_good_check_schedules_the_next_one_about_a_week_later(self) -> None:
        self.adapter.answers[self.url] = ProductData(title="Milk 1L", price=5.5, method="next-rsc")
        result = self.check()
        offer = self.saved()
        self.assertTrue(result.ok)
        self.assertEqual((offer.status, offer.valid, offer.price, offer.unit_label), ("ok", True, 5.5, "L"))
        assert offer.next_check is not None
        days = (dt.datetime.fromisoformat(offer.next_check) - NOW).total_seconds() / 86400
        self.assertTrue(7 * 0.9 <= days <= 7 * 1.1, days)
        self.assertIsNotNone(offer.last_changed)

    def test_failures_are_named_and_retried_next_day(self) -> None:
        cases = (
            (net.Blocked("robots.txt says no"), "blocked"),
            (net.Gone("404"), "gone"),
            (net.NetError("timeout"), "down"),
            (ParseError("no data"), "changed"),
        )
        for error, status in cases:
            with self.subTest(status=status):
                self.db.update_offer(self.offer, url=self.url, item_id=self.item)  # no failures behind it
                self.adapter.answers[self.url] = error
                self.check()
                offer = self.saved()
                self.assertEqual((offer.status, offer.valid), (status, False))
                assert offer.next_check is not None
                self.assertEqual(dt.datetime.fromisoformat(offer.next_check) - NOW, dt.timedelta(hours=24))

    def test_a_rate_limit_waits_as_long_as_the_site_asked(self) -> None:
        self.adapter.answers[self.url] = net.RateLimited("slow down", 3600)
        self.check()
        offer = self.saved()
        assert offer.next_check is not None
        self.assertEqual(dt.datetime.fromisoformat(offer.next_check) - NOW, dt.timedelta(hours=1))

    def wait_after_check(self) -> dt.timedelta:
        self.check()
        offer = self.saved()
        assert offer.next_check is not None
        return dt.datetime.fromisoformat(offer.next_check) - NOW

    def test_a_page_that_keeps_failing_is_read_less_and_less_often(self) -> None:
        self.adapter.answers[self.url] = net.RateLimited("slow down", 120)
        waits = [self.wait_after_check() for _ in range(4)]
        day, week = dt.timedelta(days=1), dt.timedelta(days=7)
        self.assertEqual(waits, [dt.timedelta(minutes=2), day, week, week])
        self.adapter.answers[self.url] = ProductData(title="Milk", price=5.5)
        self.check()
        self.assertEqual(self.saved().fails, 0)
        self.adapter.answers[self.url] = net.Gone("404")
        self.assertEqual([self.wait_after_check() for _ in range(2)], [day, week])

    def test_a_run_out_of_requests_saves_nothing(self) -> None:
        self.adapter.answers[self.url] = net.BudgetSpent("used up")
        self.assertEqual(self.checker.run_due(), (0, 0, 0))
        offer = self.saved()
        self.assertEqual((offer.status, offer.fails, offer.next_check), ("unchecked", 0, NOW.isoformat()))

    def test_validity_keeps_a_vendors_status_when_it_could_not_be_probed(self) -> None:
        self.db.set_vendor_status(self.vendor.id, "ok", "fine")
        self.adapter.health = Health("budget", "used up")
        self.assertNotIn(self.vendor.id, self.checker.validity())
        vendor = self.db.vendor(self.vendor.id)
        assert vendor is not None
        self.assertEqual(vendor.status, "ok")

    def test_validity_leaves_a_page_that_keeps_failing_until_it_is_due(self) -> None:
        self.adapter.answers[self.url] = net.Gone("404")
        self.check()
        self.check()
        self.adapter.answers[self.url] = ProductData(title="Milk", price=5.5)
        self.checker.validity()
        self.assertEqual(self.saved().status, "gone")

    def test_tracking_parameters_are_dropped_from_a_pasted_url(self) -> None:
        url = "https://coldstorage.com.sg/product/tea?_pos=3&_sid=abc&variant=2&utm_source=x"
        clean = "https://coldstorage.com.sg/product/tea?variant=2"
        self.adapter.answers[clean] = ProductData(title="Tea", price=2.0)
        self.checker.add_urls([url], None)
        self.assertIn(clean, [o.url for o in self.db.offers()])

    def test_last_changed_moves_only_when_the_price_does(self) -> None:
        self.adapter.answers[self.url] = ProductData(title="Milk", price=5.5)
        self.check()
        first = self.saved().last_changed
        self.now = NOW + dt.timedelta(days=7)
        self.check()
        self.assertEqual(self.saved().last_changed, first)
        self.adapter.answers[self.url] = ProductData(title="Milk", price=5.2)
        self.check()
        self.assertNotEqual(self.saved().last_changed, first)

    def test_a_drop_to_the_target_notifies_once(self) -> None:
        self.adapter.answers[self.url] = ProductData(title="Milk", price=5.5, currency="SGD")
        self.check()
        self.adapter.answers[self.url] = ProductData(title="Milk", price=4.9, currency="SGD")
        self.check()
        self.adapter.answers[self.url] = ProductData(title="Milk", price=4.8, currency="SGD")
        self.check()
        self.assertEqual(len(self.sent), 1)
        self.assertIn("S$ 4.90", self.sent[0][1])

    def test_run_due_checks_only_due_offers(self) -> None:
        self.adapter.answers[self.url] = ProductData(title="Milk", price=5.5)
        self.assertEqual(self.checker.run_due(), (1, 1, 0))
        self.assertEqual(self.checker.run_due(), (0, 0, 0))  # next one is a week away

    def test_the_schedule_is_spread_over_one_period(self) -> None:
        ids = list(range(1, 15))
        spread = checker.spread(ids, 7, NOW, random.Random(2))  # noqa: S311 - scheduling jitter
        moments = sorted(dt.datetime.fromisoformat(when) for _id, when in spread)
        self.assertEqual(len(spread), 14)
        self.assertGreaterEqual(moments[0], NOW)
        self.assertLessEqual(moments[-1], NOW + dt.timedelta(days=7))
        per_day = [
            sum(1 for m in moments if NOW + dt.timedelta(days=d) <= m < NOW + dt.timedelta(days=d + 1))
            for d in range(7)
        ]
        self.assertEqual(per_day, [2] * 7)  # each offer once, evenly

    def test_validity_probes_vendors_and_retries_failed_offers(self) -> None:
        self.adapter.answers[self.url] = net.NetError("down")
        self.check()
        self.adapter.answers[self.url] = ProductData(title="Milk", price=5.5)
        health = self.checker.validity()
        self.assertEqual(health[self.vendor.id].status, "ok")
        self.assertEqual(self.saved().status, "ok")
        vendor = self.db.vendor(self.vendor.id)
        assert vendor is not None
        self.assertEqual(vendor.status, "ok")


class ScriptedAdapter(FakeAdapter):
    """Answers a URL with the next item of a script (the last one repeats)."""

    def __init__(self, script: list[ProductData | Exception]) -> None:
        super().__init__()
        self.script = script
        self.reads = 0

    def fetch(self, client: net.Polite, vendor: Vendor, url: str) -> ProductData:
        del client, vendor, url
        answer = self.script[min(self.reads, len(self.script) - 1)]
        self.reads += 1
        if isinstance(answer, Exception):
            raise answer
        return answer


class RetryTest(unittest.TestCase):
    GOOD = ProductData(title="Milk 1L", price=5.5, method="json-ld")

    def setUp(self) -> None:
        self.db = memory_db()
        self.addCleanup(self.db.close)
        self.db.seed_vendors(PRESETS)
        self.tick = Clock()
        self.client = net.Polite(transport=FakeTransport(), clock=self.tick, sleep=self.tick.sleep)

    def run_check(self, key: str, script: list[ProductData | Exception]) -> tuple[checker.CheckResult, ScriptedAdapter]:
        vendor = next(v for v in self.db.vendors() if v.key == key)
        adapter = ScriptedAdapter(script)
        worker = checker.Checker(
            self.db,
            self.client,
            parse_days=lambda: 7,
            notify_drop=None,
            clock=lambda: NOW,
            rng=random.Random(1),  # noqa: S311 - scheduling jitter
            adapter_for=lambda _vendor: adapter,
        )
        return worker.read_with_retries(vendor, f"{vendor.base_url}/products/milk"), adapter

    def test_a_short_retry_after_is_waited_out_and_read_again(self) -> None:
        result, adapter = self.run_check("cold-storage", [net.RateLimited("slow", 30), self.GOOD])
        self.assertTrue(result.ok)
        self.assertEqual((adapter.reads, self.tick.slept), (2, [31]))

    def test_a_wait_the_store_names_longer_than_the_limit_is_only_scheduled(self) -> None:
        result, adapter = self.run_check("jaya-grocer", [net.RateLimited("slow", 900), self.GOOD])
        self.assertEqual(
            (result.status, result.retry_after, adapter.reads, self.tick.slept), ("rate_limited", 900, 1, [])
        )

    def test_tries_stop_at_the_rule_and_the_reason_says_so(self) -> None:
        result, adapter = self.run_check("jaya-grocer", [net.RateLimited("slow", 120)])
        self.assertEqual((result.status, adapter.reads), ("rate_limited", 3))
        self.assertIn("read 3 times", result.reason)

    def test_lotuss_and_aeon_are_read_once(self) -> None:
        for key in ("lotuss", "aeon"):
            with self.subTest(key=key):
                _result, adapter = self.run_check(key, [net.RateLimited("slow", 10), self.GOOD])
                self.assertEqual(adapter.reads, 1)

    def test_a_network_error_is_retried_once_after_a_minute(self) -> None:
        result, adapter = self.run_check("fairprice", [net.NetError("timeout"), net.NetError("timeout")])
        self.assertEqual((result.status, adapter.reads, self.tick.slept), ("down", 2, [61]))

    def test_walls_missing_and_changed_pages_are_never_retried(self) -> None:
        for error in (net.Blocked("wall"), net.Gone("404"), ParseError("changed")):
            with self.subTest(error=type(error).__name__):
                _result, adapter = self.run_check("cold-storage", [error, self.GOOD])
                self.assertEqual(adapter.reads, 1)

    def test_the_stop_event_ends_a_wait(self) -> None:
        stop = threading.Event()
        stop.set()
        self.client.stop = stop
        result, adapter = self.run_check("cold-storage", [net.RateLimited("slow", 30), self.GOOD])
        self.assertEqual((result.status, adapter.reads), ("rate_limited", 1))

    def test_a_429_without_a_header_waits_the_stores_default(self) -> None:
        transport = FakeTransport()
        transport.add("https://www.jayagrocer.com/products/milk", "slow", 429)
        client = net.Polite(transport=transport, clock=self.tick, sleep=self.tick.sleep)
        client.retry_defaults["www.jayagrocer.com"] = 120
        with self.assertRaises(net.RateLimited) as caught:
            client.request("https://www.jayagrocer.com/products/milk")
        self.assertEqual(caught.exception.retry_after, 120)


class RoundRobinTest(unittest.TestCase):
    def test_hosts_take_turns_in_first_due_order(self) -> None:
        db = memory_db()
        self.addCleanup(db.close)
        db.seed_vendors(PRESETS)
        cold = next(v for v in db.vendors() if v.key == "cold-storage")
        urls = [
            "https://coldstorage.com.sg/product/a1",
            "https://coldstorage.com.sg/product/a2",
            "https://shop.example/p/b1",
        ]
        for url in urls:
            db.add_offer(cold.id, url, next_check=NOW.isoformat())
        offers = db.due_offers("9999-01-01", 10)
        self.assertEqual([o.url for o in offers], urls)
        self.assertEqual([o.url for o in checker.round_robin(offers)], [urls[0], urls[2], urls[1]])


class ManualAndBulkTest(unittest.TestCase):
    def setUp(self) -> None:
        self.db = memory_db()
        self.addCleanup(self.db.close)
        self.db.seed_vendors(PRESETS)
        self.transport = FakeTransport()
        self.checker = checker.Checker(self.db, polite(self.transport), parse_days=lambda: 7, clock=lambda: NOW)

    def test_several_urls_for_one_product_across_shops(self) -> None:
        item = self.db.add_item("Kirei Kirei hand soap 250ml")
        venus = "https://www.venusbeauty.com.sg/kirei-kirei-handwash-250ml-blooming-floral.html"
        fairprice = "https://www.fairprice.com.sg/product/supreme-gold-1121-basmati-rice-5kg-13194415"
        other = "https://shop.example.sg/kirei"
        self.transport.add(venus, fixture("magento_product.html"))
        self.transport.add(fairprice, fixture("fairprice_product.html"))
        self.transport.add(other, '<meta property="product:price:amount" content="3.10"><title>Kirei</title>')
        added, read, duplicates, problems = self.checker.add_urls([venus, fairprice, other, venus], item)
        self.assertEqual((added, read, duplicates, problems), (3, 3, 1, []))
        offers = self.db.offers(item_id=item)
        names = {self.db.vendor(o.vendor_id).name for o in offers}  # type: ignore[union-attr]
        self.assertEqual(names, {"Venus Beauty", "FairPrice", "shop.example.sg"})

    def test_a_blocked_shop_takes_a_price_entered_by_hand(self) -> None:
        aeon = next(v for v in self.db.vendors() if v.key == "aeon")
        url = "https://myaeon2go.com/products/example"
        self.transport.add("https://myaeon2go.com/products/", fixture("bot_wall.html"), status=403)
        offer_id = self.db.add_offer(aeon.id, url)
        self.db.set_manual_price(
            offer_id, price=4.5, regular_price=None, in_stock=True, currency="MYR", at=NOW.isoformat()
        )
        self.assertEqual(self.db.due_offers("9999-01-01", 10), [])  # never scheduled
        offer = self.db.offer(offer_id)
        assert offer is not None
        result = self.checker.check_offer(offer, aeon)  # "Check now" still tries, and keeps the typed price
        self.assertEqual(result.status, "blocked")
        offer = self.db.offer(offer_id)
        assert offer is not None
        self.assertEqual((offer.manual, offer.valid, offer.price, offer.parse_method), (True, True, 4.5, "manual"))


class CurrencyTest(unittest.TestCase):
    """A price is in the currency of its store's country, whatever the page says."""

    def setUp(self) -> None:
        self.db = memory_db()
        self.addCleanup(self.db.close)
        self.db.seed_vendors(PRESETS)
        self.transport = FakeTransport()
        self.checker = checker.Checker(self.db, polite(self.transport), parse_days=lambda: 7, clock=lambda: NOW)

    def test_a_known_host_uses_its_vendor(self) -> None:
        url = "https://www.fairprice.com.sg/product/supreme-gold-1121-basmati-rice-5kg-13194415"
        self.transport.add(url, fixture("fairprice_product.html"))
        fairprice = next(v for v in self.db.vendors() if v.key == "fairprice")
        result = self.checker.read(fairprice, url)
        assert result.product is not None
        self.assertEqual((result.vendor_name, result.product.price, result.unit_label), ("FairPrice", 17.2, "100 g"))

    def test_a_malaysian_store_stays_in_ringgit_when_its_page_says_sgd(self) -> None:
        jaya = next(v for v in self.db.vendors() if v.key == "jaya-grocer")
        adapter = FakeAdapter()
        url = "https://www.jayagrocer.com/products/milk-1l"
        adapter.answers[url] = ProductData(title="Milk 1L", price=7.49, currency="SGD", method="shopify-js")
        reader = checker.Checker(
            self.db, polite(self.transport), parse_days=lambda: 7, clock=lambda: NOW, adapter_for=lambda _v: adapter
        )
        offer_id = self.db.add_offer(jaya.id, url)
        offer = self.db.offer(offer_id)
        assert offer is not None
        reader.check_offer(offer, jaya)
        saved = self.db.offer(offer_id)
        assert saved is not None
        self.assertEqual((saved.price, saved.currency), (7.49, "MYR"))

    def test_an_unknown_sg_host_becomes_a_singapore_vendor(self) -> None:
        url = "https://shop.example.sg/item/tea"
        self.transport.add(url, '<meta property="product:price:amount" content="3.20"><title>Tea</title>')
        added, read, _dups, problems = self.checker.add_urls([url], None)
        self.assertEqual((added, read, problems), (1, 1, []))
        offer = self.db.offers()[0]
        vendor = self.db.vendor(offer.vendor_id)
        assert vendor is not None
        self.assertEqual((vendor.country, vendor.currency, vendor.preset, offer.currency), ("SG", "SGD", False, "SGD"))

    def test_a_dot_com_shop_takes_its_country_from_the_page_currency(self) -> None:
        url = "https://shop.example.com/item/tea"
        self.transport.add(
            url,
            '<meta property="product:price:amount" content="3.20">'
            '<meta property="product:price:currency" content="SGD"><title>Tea</title>',
        )
        self.checker.add_urls([url], None)
        offer = self.db.offers()[0]
        vendor = self.db.vendor(offer.vendor_id)
        assert vendor is not None
        self.assertEqual((vendor.country, offer.currency), ("SG", "SGD"))

    def test_robots_denial_is_reported(self) -> None:
        url = "https://shop.example.com/api/item/1"
        self.transport.add("https://shop.example.com/robots.txt", "User-agent: *\nDisallow: /api/\n")
        _added, read, _dups, problems = self.checker.add_urls([url], None)
        self.assertEqual(read, 0)
        self.assertIn("robots.txt", problems[0])

    def test_country_of_host(self) -> None:
        self.assertEqual(checker.country_of_host("www.lotuss.com.my"), "MY")
        self.assertEqual(checker.country_of_host("shop.example.sg"), "SG")
        self.assertEqual(checker.country_of_host("www.jayagrocer.com"), "")


if __name__ == "__main__":
    unittest.main()
