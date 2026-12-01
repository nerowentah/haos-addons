"""The polite client: robots.txt, spacing, budgets, Retry-After and honest failures (never a way around them)."""

from __future__ import annotations

import json
import sys
import threading
import unittest
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "rootfs" / "app"))

import net
import vendors
from db import Vendor
from helpers import Clock, FakeTransport, fixture, polite
from structured import ProductData


def vendor(key: str = "cold-storage", adapter: str = "productpage", base: str = "https://coldstorage.com.sg") -> Vendor:
    return Vendor(1, key, "Example", "SG", "SGD", adapter, base, "", "", True, True, "unchecked", "", True, None)


class RobotsTest(unittest.TestCase):
    def test_a_disallowed_path_is_blocked_before_any_request(self) -> None:
        transport = FakeTransport()
        transport.add("https://shop.example/robots.txt", "User-agent: *\nDisallow: /api/\n")
        client = polite(transport)
        with self.assertRaises(net.Blocked) as caught:
            client.request("https://shop.example/api/products?q=milk")
        self.assertIn("robots.txt", str(caught.exception))
        self.assertEqual(transport.urls(), ["https://shop.example/robots.txt"])

    def test_robots_is_cached_and_a_missing_one_allows_everything(self) -> None:
        transport = FakeTransport()
        transport.add("https://shop.example/p/", "<html></html>")
        client = polite(transport)
        client.request("https://shop.example/p/1")
        client.request("https://shop.example/p/2")
        self.assertEqual(transport.urls().count("https://shop.example/robots.txt"), 1)

    def test_a_forbidden_robots_file_disallows_all(self) -> None:
        transport = FakeTransport()
        transport.add("https://shop.example/robots.txt", "", status=403)
        self.assertFalse(polite(transport).allowed("https://shop.example/p/1"))

    def test_an_html_robots_page_has_no_rules(self) -> None:
        transport = FakeTransport()
        transport.add("https://shop.example/robots.txt", "<!DOCTYPE html><html>app shell</html>")
        self.assertTrue(polite(transport).allowed("https://shop.example/p/1"))


class SpacingTest(unittest.TestCase):
    def test_requests_to_one_host_are_spaced(self) -> None:
        transport = FakeTransport()
        transport.add("https://shop.example/p/", "ok")
        clock = Clock()
        client = polite(transport, clock)
        client.request("https://shop.example/p/1")
        client.request("https://shop.example/p/2")
        self.assertGreaterEqual(sum(clock.slept), 2 * net.MIN_GAP_SECONDS - 0.01)

    def test_two_hosts_do_not_wait_on_each_other(self) -> None:
        transport = FakeTransport()
        transport.add("https://a.example/p/", "ok")
        transport.add("https://b.example/p/", "ok")
        clock = Clock()
        client = polite(transport, clock)
        client.allowed("https://a.example/p/1")
        client.allowed("https://b.example/p/1")
        clock.now += net.MIN_GAP_SECONDS
        client.request("https://a.example/p/1")
        client.request("https://b.example/p/1")
        self.assertEqual(clock.slept, [])

    def test_a_stopping_app_ends_the_wait(self) -> None:
        transport = FakeTransport()
        transport.add("https://shop.example/p/", "ok")
        stop = threading.Event()
        client = polite(transport)
        client.request("https://shop.example/p/1")  # robots.txt and a page: the fake clock sleeps
        client.stop = stop
        stop.set()
        with self.assertRaises(net.NetError) as caught:
            client.request("https://shop.example/p/2")
        self.assertIn("stopping", str(caught.exception))

    def test_the_run_budget_stops_requests(self) -> None:
        transport = FakeTransport()
        transport.add("https://shop.example/p/", "ok")
        client = polite(transport)
        client.start_run(2)  # robots.txt + one page
        client.request("https://shop.example/p/1")
        with self.assertRaises(net.BudgetSpent):
            client.request("https://shop.example/p/2")
        client.start_run(None)
        client.request("https://shop.example/p/2")

    def test_429_starts_a_cooldown_for_that_host_only(self) -> None:
        transport = FakeTransport()
        transport.add("https://slow.example/p/", "", status=429, headers={"retry-after": "120"})
        transport.add("https://fast.example/p/", "ok")
        clock = Clock()
        client = polite(transport, clock)
        with self.assertRaises(net.RateLimited) as caught:
            client.request("https://slow.example/p/1")
        self.assertEqual(caught.exception.retry_after, 120)
        before = len(transport.calls)
        with self.assertRaises(net.RateLimited):
            client.request("https://slow.example/p/2")
        self.assertEqual(len(transport.calls), before)  # not even sent
        client.request("https://fast.example/p/1")
        clock.now += 121
        transport.add("https://slow.example/p/", "ok")
        client.request("https://slow.example/p/3")

    def test_retry_after_dates_and_bounds(self) -> None:
        self.assertEqual(net.retry_after_seconds("30"), 30)
        self.assertEqual(net.retry_after_seconds(None), net.DEFAULT_RETRY_AFTER)
        self.assertEqual(net.retry_after_seconds("999999999"), net.MAX_RETRY_AFTER)
        self.assertEqual(net.retry_after_seconds("Wed, 21 Oct 2015 07:28:00 GMT", now=1445412480 - 60), 60)


class FailureTest(unittest.TestCase):
    def test_a_bot_wall_is_reported_not_bypassed(self) -> None:
        transport = FakeTransport()
        transport.add("https://shop.example/", fixture("bot_wall.html"), status=403)
        with self.assertRaises(net.Blocked) as caught:
            polite(transport).request("https://shop.example/")
        self.assertIn("DataDome", str(caught.exception))
        self.assertEqual(len(transport.calls), 2)  # robots.txt and the one page: no retries, no other tricks

    def test_status_codes_become_kinds(self) -> None:
        for status, kind in ((404, net.Gone), (410, net.Gone), (401, net.Blocked), (500, net.NetError)):
            with self.subTest(status=status):
                transport = FakeTransport()
                transport.add("https://shop.example/p/1", "nope", status=status)
                with self.assertRaises(kind):
                    polite(transport).request("https://shop.example/p/1")

    def test_only_https(self) -> None:
        with self.assertRaises(ValueError):
            polite(FakeTransport()).request("http://shop.example/")

    def test_the_user_agent_is_the_apps_own(self) -> None:
        transport = FakeTransport()
        transport.add("https://shop.example/", "ok")
        polite(transport).request("https://shop.example/")
        self.assertEqual(transport.calls[-1][2]["User-Agent"], net.USER_AGENT)


class AdapterTest(unittest.TestCase):
    def test_shopify_search_and_refresh(self) -> None:
        transport = FakeTransport()
        transport.add("https://www.bites.com.my/search/suggest.json", fixture("shopify_suggest.json"))
        transport.add(
            "https://www.bites.com.my/products/milklab-full-cream-dairy-milk-1l.js",
            json.dumps(
                {
                    "id": 1,
                    "title": "MILKLAB 1L",
                    "variants": [{"price": 749, "compare_at_price": 920, "available": True}],
                }
            ),
        )
        shop = vendor("village-grocer", "shopify", "https://www.bites.com.my")
        client = polite(transport)
        found = vendors.ShopifyAdapter().search(client, shop, "milk")
        self.assertEqual(found[0].url, "https://www.bites.com.my/products/milklab-full-cream-dairy-milk-1l")
        product = vendors.ShopifyAdapter().fetch(client, shop, found[0].url)
        self.assertEqual((product.price, product.method), (7.99, "shopify-suggest"))  # refreshed by its handle
        gone_from_search = "https://www.bites.com.my/products/milklab-full-cream-dairy-milk-1l-old"
        transport.add(
            "https://www.bites.com.my/products/milklab-full-cream-dairy-milk-1l-old.js",
            json.dumps({"id": 1, "title": "MILKLAB 1L", "variants": [{"price": 749, "available": True}]}),
        )
        product = vendors.ShopifyAdapter().fetch(client, shop, gone_from_search)
        self.assertEqual((product.price, product.method), (7.49, "shopify-js"))

    def test_an_outlet_is_read_from_its_own_host(self) -> None:
        outlet = replace(
            vendor("village-grocer", "shopify", "https://www.bites.com.my"), outlet="https://vgo.bites.com.my"
        )
        transport = FakeTransport()
        transport.add("https://vgo.bites.com.my/search/suggest.json", fixture("shopify_suggest.json"))
        vendors.ShopifyAdapter().search(polite(transport), outlet, "milk")
        self.assertTrue(any(url.startswith("https://vgo.bites.com.my/search/") for url in transport.urls()))
        self.assertTrue(vendors.host_matches(outlet, "https://vgo.bites.com.my/products/x"))
        self.assertFalse(vendors.host_matches(outlet, "https://bites.example.com/products/x"))

    def test_cold_storage_search_makes_absolute_urls(self) -> None:
        transport = FakeTransport()
        transport.add("https://coldstorage.com.sg/search", fixture("coldstorage_search.html"))
        found = vendors.ProductPageAdapter().search(polite(transport), vendor(), "milk")
        self.assertEqual(found[0].url, "https://coldstorage.com.sg/product/oatside-barista-blend-oat-milk-1l")

    def test_sheng_siong_uses_its_ddp_methods(self) -> None:
        calls: list[tuple[str, list[object]]] = []
        rows = json.loads(fixture("shengsiong_search.json"))

        def fake_call(_client: net.Polite, _base: str, method: str, params: list[object]) -> object:
            calls.append((method, params))
            return rows if method == "Products.getByAllSlugs" else rows[0]

        shop = vendor("sheng-siong", "shengsiong", "https://shengsiong.com.sg")
        adapter = vendors.ShengSiongAdapter(fake_call)
        found = adapter.search(polite(FakeTransport()), shop, "fresh milk")
        self.assertEqual(found[0].url, "https://shengsiong.com.sg/product/farm-fresh-pure-fresh-milk-2-l-3116304")
        self.assertEqual(found[0].unit_price_text, "0.3/100ml")
        product = adapter.fetch(polite(FakeTransport()), shop, found[0].url)
        self.assertEqual(product.price, 6.0)
        self.assertEqual(
            calls[1], ("Products.getOneByIdOrSlug", ["farm-fresh-pure-fresh-milk-2-l-3116304", "", {"slug": ""}, None])
        )

    def test_a_walled_websocket_is_blocked_without_echoing_the_page(self) -> None:
        text = (
            "Handshake status 200 OK -+-+- {'content-type': 'text/html'} -+-+- "
            "b'<script src=\"/_Incapsula_Resource?x=1\"></script>cip=192.0.2.10'"
        )
        failure = vendors._ws_failure("shop.example", OSError(text))
        self.assertIsInstance(failure, net.Blocked)
        self.assertNotIn("192.0.2.10", str(failure))
        plain = vendors._ws_failure("shop.example", OSError("timed out -+-+- secret body"))
        self.assertEqual(str(plain), "shop.example could not be reached: timed out")

    def test_search_results_matching_the_words_come_first(self) -> None:
        found = [
            ProductData(title="Hair Shampoo 1000g", price=19.9),
            ProductData(title="Kirei Kirei Handwash 250ml", price=2.85),
        ]
        self.assertEqual([p.title for p in vendors.rank(found, "kirei kirei")], ["Kirei Kirei Handwash 250ml"])
        self.assertEqual(len(vendors.rank(found, "toothpaste")), 2)  # nothing matches: keep the shop's own order

    def test_probe_reports_a_blocked_vendor(self) -> None:
        transport = FakeTransport()
        transport.add("https://myaeon2go.com/", fixture("bot_wall.html"), status=403)
        health = vendors.ProductPageAdapter().probe(polite(transport), vendor("aeon", base="https://myaeon2go.com"))
        self.assertEqual(health.status, "blocked")

    def test_manual_only_stores_are_reported_as_such_without_a_request(self) -> None:
        transport = FakeTransport()
        health = vendors.ProductPageAdapter().probe(polite(transport), vendor("mydin", base="https://mydin.my"))
        self.assertEqual(health.status, "unchecked")
        self.assertIn("by hand", health.reason)
        self.assertEqual(transport.calls, [])


if __name__ == "__main__":
    unittest.main()
