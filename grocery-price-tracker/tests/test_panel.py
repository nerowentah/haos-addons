"""The panel: every section renders, the CRUD forms work end to end, and bad input comes back as a message."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "rootfs" / "app"))

import config
import main
import store
import webui
from db import Rate
from helpers import NOW, STORED, FakeSupervisor, FakeTransport, fixture, memory_db, polite
from structured import ProductData


def walk(node: object) -> list[dict[str, object]]:
    """Every mapping in the view model."""

    out: list[dict[str, object]] = []
    stack = [node]
    while stack:
        current = stack.pop()
        if isinstance(current, dict):
            out.append(current)
            stack.extend(current.values())
        elif isinstance(current, list):
            stack.extend(current)
    return out


class PanelTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.supervisor = FakeSupervisor()
        self.db = memory_db()
        self.addCleanup(self.db.close)
        self.transport = FakeTransport()
        self.app = main.App(
            config.load_config(STORED),
            self.supervisor,
            store.Store(Path(tmp.name) / "state.json"),
            self.db,
            dict(STORED),
            client=polite(self.transport),
            clock=lambda: NOW,
        )
        self.app.refresh_phones()

    def act(self, action_id: str, **args: object) -> str | None:
        return self.app.panel_action(action_id, webui.PanelArgs(args))

    def run_jobs(self) -> None:
        while not self.app.jobs.empty():
            label, job = self.app.jobs.get()
            self.app.run_job(label, job)

    def state(self) -> dict[str, object]:
        model = self.app.panel_state()
        json.dumps(model)  # what the page receives
        return model

    def test_an_empty_database_renders_every_section(self) -> None:
        model = self.state()
        sections = model["sections"]
        assert isinstance(sections, list)
        titles = [s["title"] for s in sections]
        self.assertEqual(
            titles,
            [
                "Price comparison",
                "Cheapest to buy at each store",
                "Overview",
                "Cheapest to buy",
                "Product URLs",
                "Home inventory",
                "Vendors & sources",
            ],
        )
        pages = model["pages"]
        assert isinstance(pages, list)
        self.assertEqual({s["page"] for s in sections}, {p["id"] for p in pages})

    def test_every_action_in_the_page_is_handled(self) -> None:
        self.act("item.add", name="Milk", to_buy_qty="2", target_price="")
        actions = {d["id"] for d in walk(self.state()) if "form" in d and "submit" in d}
        unknown = []
        for action_id in actions:
            try:
                self.act(str(action_id))
            except webui.PanelError as err:
                if "Unknown action" in str(err):
                    unknown.append(action_id)
        self.assertEqual(unknown, [])

    def test_item_crud(self) -> None:
        self.act("item.add", name="Fresh milk", size="1L", target_price="6.50", to_buy_qty="2")
        item = self.db.items()[0]
        self.assertEqual((item.name, item.target_price, item.to_buy_qty), ("Fresh milk", 6.5, 2))
        self.act("item.edit", id=str(item.id), name="Milk", to_buy_qty="0")
        self.assertEqual(self.db.items()[0].name, "Milk")
        self.act("item.show", id=str(item.id))
        cards = [c.get("id") for c in walk(self.state())]
        self.assertIn(f"item-{item.id}", cards)
        self.act("item.delete", id=str(item.id))
        self.assertEqual(self.db.items(), [])

    def test_barcodes_of_an_item_that_differ_are_marked(self) -> None:
        self.act("item.add", name="Paste")
        item = self.db.items()[0]
        vendors = {v.key: v for v in self.db.vendors()}
        mine = self.db.add_offer(vendors["jaya-grocer"].id, "https://www.jayagrocer.com/products/p", item_id=item.id)
        theirs = self.db.add_offer(vendors["fairprice"].id, "https://www.fairprice.com.sg/product/p", item_id=item.id)
        self.act(
            "offer.edit",
            id=str(mine),
            item_id=str(item.id),
            url="https://www.jayagrocer.com/products/p",
            barcode="9556031159534",
        )
        self.db.record_check(
            theirs, status="ok", reason="", valid=True, next_check="x", price=6.1, barcode="9556031159541"
        )
        self.db.record_check(mine, status="ok", reason="", valid=True, next_check="x", price=9, barcode="9556031159541")
        saved = self.db.offer(mine)
        assert saved is not None
        self.assertEqual((saved.barcode, saved.barcode_manual), ("9556031159534", True))  # a check keeps the typed one
        text = json.dumps(self.state())
        self.assertIn("barcodes differ", text)
        self.assertIn("9556031159541", text)
        with self.assertRaises(webui.PanelError):
            self.act(
                "offer.edit",
                id=str(mine),
                item_id=str(item.id),
                url="https://www.jayagrocer.com/products/p",
                barcode="123",
            )
        self.act(
            "offer.edit",
            id=str(mine),
            item_id=str(item.id),
            url="https://www.jayagrocer.com/products/q",
            barcode="9556031159534",
        )
        moved = self.db.offer(mine)
        assert moved is not None
        self.assertEqual(moved.barcode, "")  # another page: another pack until it is read

    def test_url_adds_queue_behind_each_other(self) -> None:
        for name in ("a", "b"):
            self.act("inv.add", name=name, qty="0", urls=f"https://shop.example/{name}")
        self.assertEqual(self.app.jobs.qsize(), 2)

    def test_bulk_urls_and_notes_on_several_lines(self) -> None:
        self.act("item.add", name="Kirei Kirei 250ml", notes="refill\nor bottle")
        item = self.db.items()[0]
        self.assertEqual(item.notes, "refill\nor bottle")
        venus = "https://www.venusbeauty.com.sg/kirei-kirei-handwash-250ml-blooming-floral.html"
        self.transport.add(venus, fixture("magento_product.html"))
        self.act("offer.bulk", urls=f"{venus}\r\n\n{venus}\n", item_id=str(item.id))
        self.run_jobs()
        offers = self.db.offers(item_id=item.id)
        self.assertEqual([o.price for o in offers], [2.85])  # the same address twice is tracked once
        with self.assertRaises(webui.PanelError):
            self.act("offer.bulk", urls="https://ok.example/p\nnot a url")

    def test_enter_a_price_by_hand(self) -> None:
        aeon = next(v for v in self.db.vendors() if v.key == "aeon")
        offer_id = self.db.add_offer(aeon.id, "https://myaeon2go.com/products/example")
        self.act("offer.manual", id=str(offer_id), price="4.50", regular_price="5.00", in_stock=True)
        offer = self.db.offer(offer_id)
        assert offer is not None
        self.assertEqual((offer.price, offer.regular_price, offer.manual, offer.currency), (4.5, 5.0, True, "MYR"))
        with self.assertRaises(webui.PanelError):
            self.act("offer.manual", id=str(offer_id), price="")

    def test_bad_input_is_a_message(self) -> None:
        for action_id, args in (
            ("item.add", {"name": ""}),
            ("item.add", {"name": "x", "target_price": "cheap"}),
            ("item.edit", {"id": "../1", "name": "x"}),
            ("offer.add", {"url": "http://shop.example/p"}),
            ("inv.urls", {"id": "1", "urls": "https://ok.example/p"}),
            ("inv.add", {"name": "Eggs", "qty": "-1"}),
            ("inv.add", {"name": "Eggs", "qty": "1", "expiry": "tomorrow"}),
            ("area.add", {"area": "Atlantis|"}),
            ("nope", {}),
        ):
            with self.subTest(action=action_id, args=args), self.assertRaises(webui.PanelError):
                self.act(action_id, **args)

    def test_product_url_flow(self) -> None:
        url = "https://www.fairprice.com.sg/product/supreme-gold-1121-basmati-rice-5kg-13194415"
        self.transport.add(url, fixture("fairprice_product.html"))
        self.act("item.add", name="Rice 5kg", to_buy_qty="1")
        item = self.db.items()[0]
        self.act("offer.add", url=url, item_id=str(item.id))
        self.run_jobs()
        offer = self.db.offers()[0]
        self.assertEqual((offer.price, offer.valid, offer.currency), (17.2, True, "SGD"))
        stores = next(d for d in walk(self.state()) if d.get("id") == "baskets")
        rows = json.loads(json.dumps(stores["table"]))["rows"]
        self.assertEqual(rows[0]["cells"]["store"]["text"], "FairPrice")
        self.act("offer.delete", id=str(offer.id))
        self.assertEqual(self.db.offers(), [])

    def test_inventory_crud_and_restock(self) -> None:
        self.act("item.add", name="Eggs")
        item = self.db.items()[0]
        self.act(
            "inv.add",
            name="Eggs tray",
            item_id=str(item.id),
            qty="2",
            unit="pcs",
            location="Fridge",
            expiry="2026-03-11",
            min_qty="10",
        )
        row = self.db.inventory()[0]
        self.act("inv.adjust", id=str(row.id), delta="-1")
        self.assertEqual(self.db.inventory()[0].qty, 1)
        wanted = next(d for d in walk(self.state()) if d.get("id") == "cheapest-items")
        rows = json.loads(json.dumps(wanted["table"]))["rows"]
        self.assertEqual(rows[0]["cells"]["need"]["text"], "9")
        self.act("inv.edit", id=str(row.id), name="Eggs", qty="12", location="Fridge", min_qty="10")
        self.act("inv.delete", id=str(row.id))
        self.assertEqual(self.db.inventory(), [])

    def test_vendor_edit_toggle_and_custom_vendor(self) -> None:
        village = next(v for v in self.db.vendors() if v.key == "village-grocer")
        self.act(
            "vendor.edit",
            id=str(village.id),
            name="Village Grocer",
            outlet="https://vgo.bites.com.my",
            postcode="",
            enabled=True,
        )
        saved = self.db.vendor(village.id)
        assert saved is not None
        self.assertEqual(saved.outlet, "https://vgo.bites.com.my")
        with self.assertRaises(webui.PanelError):
            self.act("vendor.edit", id=str(village.id), name="x", outlet="https://evil.example")
        self.app.panel_toggle(f"vendor:{village.id}", False)
        saved = self.db.vendor(village.id)
        assert saved is not None
        self.assertFalse(saved.enabled)
        self.act("vendor.add", name="Shop", url="https://shop.example", country="MY", adapter="shopify")
        custom = next(v for v in self.db.vendors() if v.name == "Shop")
        self.act("vendor.delete", id=str(custom.id))
        with self.assertRaises(webui.PanelError):
            self.act("vendor.delete", id=str(village.id))

    def test_option_toggles_write_options(self) -> None:
        self.app.panel_toggle("opt:notify_on_price_drop", False)
        self.assertFalse(self.supervisor.written[-1]["notify_on_price_drop"])
        with self.assertRaises(webui.PanelError):
            self.app.panel_toggle("opt:unknown", True)

    def test_typeahead_sources(self) -> None:
        self.act("item.add", name="Fresh milk", brand="Example")
        self.assertEqual(self.app.panel_options("items", "milk")[0]["label"], "Fresh milk")
        self.assertEqual(self.app.panel_options("nope", "x"), [])

    def test_inventory_rows_take_store_urls(self) -> None:
        jaya = "https://www.jayagrocer.com/products/kirei-kirei-250ml"
        venus = "https://www.venusbeauty.com.sg/kirei-kirei-handwash-250ml-blooming-floral.html"
        self.transport.add(venus, fixture("magento_product.html"))
        self.transport.add(
            "https://www.jayagrocer.com/search/suggest.json",
            json.dumps({"resources": {"results": {"products": []}}}),
        )
        self.transport.add(jaya, "<html></html>")
        self.transport.add(
            jaya + ".js",
            json.dumps({"id": 1, "title": "Kirei Kirei 250ml", "variants": [{"price": 990, "available": True}]}),
        )
        self.act("inv.add", name="Kirei Kirei hand soap", qty="1", location="Bathroom", urls=f"{jaya}\n{venus}")
        self.run_jobs()
        row = self.db.inventory()[0]
        assert row.item_id is not None
        offers = self.db.offers(item_id=row.item_id)
        self.assertEqual(sorted((o.currency, o.price) for o in offers), [("MYR", 9.9), ("SGD", 2.85)])
        self.db.add_rate(Rate("2026-03-09", "SGD", "MYR", 3.2, "test"))
        card = next(d for d in walk(self.state()) if d.get("id") == "inventory")
        cells = json.loads(json.dumps(card["table"]))["rows"][0]["cells"]
        self.assertEqual(cells["cheapest"]["text"], "≈ RM 9.12")  # S$ 2.85 x 3.2 is cheaper than RM 9.90
        self.assertEqual(cells["links"]["text"], "2 / 2")
        # more pages for the same row go to the same item
        self.act("inv.urls", id=str(row.id), urls=jaya + "-refill")
        self.assertEqual(self.app.jobs.qsize(), 1)
        self.act("inv.prices", id=str(row.id))
        self.assertTrue(any(d.get("id") == f"item-{row.item_id}" for d in walk(self.state())))

    def test_search_results_take_the_stores_currency(self) -> None:
        jaya = next(v for v in self.db.vendors() if v.key == "jaya-grocer")
        self.app.search_result = main.SearchResult(
            "milk",
            [
                (
                    jaya.id,
                    jaya.name,
                    [ProductData(title="Milk", price=7.49, url="https://www.jayagrocer.com/products/milk")],
                    "",
                )
            ],
            0,
        )
        sections = self.state()["sections"]
        assert isinstance(sections, list)
        comparison = next(s for s in sections if s["title"] == "Price comparison")
        card = next(d for d in walk(comparison) if d.get("id") == "search")  # the results sit under the matrix
        cells = json.loads(json.dumps(card["table"]))["rows"][0]["cells"]
        self.assertEqual(cells["price"]["text"], "RM 7.49")
        overview = next(s for s in sections if s["title"] == "Overview")
        self.assertFalse(any(d.get("id") == "search" for d in walk(overview)))

    def test_each_store_lists_the_items_it_sells_cheapest(self) -> None:
        milk = self.db.add_item("Fresh milk", size="1L")
        eggs = self.db.add_item("Eggs", size="10")
        vendors = {v.key: v for v in self.db.vendors()}
        prices = (("jaya-grocer", milk, 7.49), ("village-grocer", milk, 8.20), ("jaya-grocer", eggs, 5.0))
        for key, item, price in prices:
            offer = self.db.add_offer(vendors[key].id, f"https://{key}.example/p/{item}", item_id=item)
            self.db.record_check(
                offer, status="ok", reason="", valid=True, next_check=NOW.isoformat(), price=price, currency="MYR"
            )
        sections = self.state()["sections"]
        assert isinstance(sections, list)
        picks = next(s for s in sections if s["title"] == "Cheapest to buy at each store")
        card = next(d for d in walk(picks) if d.get("id") == "store-picks")
        table = json.loads(json.dumps(card["table"]))
        self.assertEqual(table["row_filter"], "Store")
        rows = table["rows"]
        self.assertEqual([r["group"] for r in rows], ["Jaya Grocer", "Jaya Grocer"])  # Village Grocer wins nothing
        milk_row = next(r for r in rows if r["cells"]["item"]["text"] == "Fresh milk")
        self.assertEqual(milk_row["cells"]["price"]["text"], "RM 7.49")
        self.assertIn("Village Grocer", milk_row["cells"]["next"]["sub"])
        matrix = next(s for s in sections if s["title"] == "Price comparison")
        grid = json.loads(json.dumps(next(d for d in walk(matrix) if d.get("id") == "items")["table"]))
        self.assertEqual((grid["sortable"], grid["column_filter"]), (True, "Store"))
        self.assertIn("Jaya Grocer", {c["group"] for c in grid["columns"]})

    def test_stock_in_and_out_is_journaled_and_valued(self) -> None:
        item = self.db.add_item("Fresh milk", size="1L")
        jaya = next(v for v in self.db.vendors() if v.key == "jaya-grocer")
        offer = self.db.add_offer(jaya.id, "https://www.jayagrocer.com/products/milk", item_id=item)
        self.db.record_check(
            offer, status="ok", reason="", valid=True, next_check=NOW.isoformat(), price=7.5, currency="MYR"
        )
        self.act(
            "inv.add", name="Milk", item_id=str(item), qty="2", unit="pcs", location="Fridge",
            expiry="2026-12-20", min_qty="3", barcode="0123456789",
        )  # fmt: skip
        row = self.db.inventory()[0]
        self.assertEqual(row.barcode, "0123456789")
        self.act("inv.stock", id=str(row.id), qty="4", expiry="2026-12-10")
        self.act("inv.use", id=str(row.id), qty="1")
        self.act("inv.use", id=str(row.id), qty="99")  # more than is left: only what was there is taken
        row = self.db.inventory()[0]
        self.assertEqual((row.qty, row.expiry), (0.0, "2026-12-10"))  # the earlier best-before date wins
        changes = [(c.delta, c.qty_after, c.reason) for c in self.db.stock_log()]
        self.assertEqual(
            changes,
            [(-5.0, 0.0, "used"), (-1.0, 5.0, "used"), (4.0, 6.0, "bought"), (2.0, 2.0, "added to the inventory")],
        )
        self.act("inv.stock", id=str(row.id), qty="2")
        sections = self.state()["sections"]
        assert isinstance(sections, list)
        inventory = next(s for s in sections if s["title"] == "Home inventory")
        card = next(d for d in walk(inventory) if d.get("id") == "inventory")
        grid = json.loads(json.dumps(card["table"]))
        self.assertEqual((grid["row_filter"], grid["sortable"]), ("Place", True))
        first = grid["rows"][0]
        self.assertEqual(
            (first["group"], first["cells"]["worth"]["text"], first["cells"]["short"]["text"]),
            ("Fridge", "RM 15.00", "1"),
        )
        self.assertIn("0123456789", first["search"])
        self.assertTrue(any(d.get("id") == "stock-journal" for d in walk(inventory)))

    def test_the_matrix_has_a_search_box_that_matches_items_and_stores(self) -> None:
        item = self.db.add_item("Fresh milk", brand="Example", size="1L", category="Dairy")
        jaya = next(v for v in self.db.vendors() if v.key == "jaya-grocer")
        offer = self.db.add_offer(jaya.id, "https://www.jayagrocer.com/products/milk", item_id=item)
        self.db.record_check(
            offer, status="ok", reason="", valid=True, next_check=NOW.isoformat(), price=7.49, currency="MYR"
        )
        card = next(d for d in walk(self.state()) if d.get("id") == "items")
        model = json.loads(json.dumps(card["table"]))
        self.assertEqual(model["search_action"], "search.run")
        self.assertTrue(model["search"])
        text = model["rows"][0]["search"]
        for word in ("Fresh milk", "Example", "1L", "Dairy", "Jaya Grocer"):
            self.assertIn(word, text)
        self.assertNotIn("7.49", text)

    def test_tracking_a_search_result_without_an_item_makes_one(self) -> None:
        jaya = next(v for v in self.db.vendors() if v.key == "jaya-grocer")
        url = "https://www.jayagrocer.com/products/example-oat-milk-1l"
        self.act("search.link", vendor_id=str(jaya.id), url=url, title="Example Oat Milk 1L", item_id="")
        item = self.db.items()[0]
        self.assertEqual((item.name, item.size), ("Example Oat Milk 1L", "1 L"))
        self.assertEqual(self.db.offers()[0].item_id, item.id)
        other = self.db.add_item("Oat milk")
        self.act("search.link", vendor_id=str(jaya.id), url=url + "-2", title="x", item_id=str(other))
        self.assertEqual(len(self.db.items()), 2)
        self.assertEqual(self.db.offers(item_id=other)[0].url, url + "-2")

    def test_the_exchange_rate_converts_both_ways(self) -> None:
        self.db.add_rate(Rate("2026-03-09", "SGD", "MYR", 3.2, "test"))
        card = next(d for d in walk(self.state()) if d.get("id") == "fx")
        stats = {s["label"]: s["value"] for s in card["stats"]}  # type: ignore[attr-defined]
        self.assertEqual((stats["1 S$"], stats["RM 1"]), ("RM 3.2000", "S$ 0.3125"))

    def test_a_custom_vendor_can_change_country(self) -> None:
        self.act("vendor.add", name="Shop", url="https://shop.example.com", country="MY", adapter="productpage")
        shop = next(v for v in self.db.vendors() if v.name == "Shop")
        self.db.add_offer(shop.id, "https://shop.example.com/p")
        self.act("vendor.edit", id=str(shop.id), name="Shop", outlet="", country="SG", enabled=True)
        self.assertEqual(self.db.offers()[0].currency, "SGD")

    def test_the_price_matrix_marks_the_cheapest_and_dearest(self) -> None:
        item = self.db.add_item("Milk 1L", to_buy_qty=1)
        vendors = {v.key: v for v in self.db.vendors()}
        for key, url, price in (
            ("jaya-grocer", "https://www.jayagrocer.com/products/milk", 7.49),
            ("village-grocer", "https://www.bites.com.my/products/milk", 7.99),
            ("cold-storage", "https://coldstorage.com.sg/product/milk", 2.10),
        ):
            offer = self.db.add_offer(vendors[key].id, url, item_id=item)
            self.db.record_check(
                offer,
                status="ok",
                reason="",
                valid=True,
                next_check=NOW.isoformat(),
                price=price,
                currency=vendors[key].currency,
                at=NOW.isoformat(),
            )
        self.db.add_rate(Rate("2026-03-09", "SGD", "MYR", 3.2, "test"))
        card = next(d for d in walk(self.state()) if d.get("id") == "items")
        model = json.loads(json.dumps(card["table"]))
        labels = {c["key"]: c["label"] for c in model["columns"]}
        by_label = {labels[k]: v for k, v in model["rows"][0]["cells"].items()}
        self.assertEqual(model["columns"][1]["fill"], "best")
        self.assertTrue(model["columns"][0]["sticky"])
        self.assertEqual((by_label["Cheapest!"]["text"], by_label["Cheapest!"]["chip"]), ("≈ RM 6.72", "Cold Storage"))
        self.assertEqual((by_label["Cold Storage"]["fill"], by_label["Village Grocer"]["fill"]), ("good", "bad"))
        self.assertEqual(by_label["Jaya Grocer"]["fill"], "")
        self.assertNotIn("FairPrice", by_label)  # no price anywhere in that column
        blocked = self.db.add_offer(vendors["fairprice"].id, "https://www.fairprice.com.sg/product/milk", item_id=item)
        self.db.record_check(blocked, status="gone", reason="404", valid=False, next_check=NOW.isoformat())
        other = self.db.add_item("Tea")
        tea = self.db.add_offer(vendors["fairprice"].id, "https://www.fairprice.com.sg/product/tea", item_id=other)
        self.db.record_check(
            tea, status="ok", reason="", valid=True, next_check=NOW.isoformat(), price=3.0, at=NOW.isoformat()
        )
        card = next(d for d in walk(self.state()) if d.get("id") == "items")
        model = json.loads(json.dumps(card["table"]))
        labels = {c["key"]: c["label"] for c in model["columns"]}
        milk = next(r for r in model["rows"] if r["id"] == str(item))
        self.assertEqual({labels[k]: v for k, v in milk["cells"].items()}["FairPrice"]["text"], "Gone")
        self.assertIn("Last updated", model["note"])

    def test_a_job_runs_only_once_at_a_time(self) -> None:
        self.act("run.due")
        with self.assertRaises(webui.PanelError):
            self.act("run.due")


if __name__ == "__main__":
    unittest.main()
