"""The structured-data readers, pinned to the data shapes the vendors really send (trimmed fixtures)."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "rootfs" / "app"))

import structured
import units
from helpers import fixture


class ProductPageTest(unittest.TestCase):
    def test_fairprice_json_ld_with_a_stray_brace(self) -> None:
        url = "https://www.fairprice.com.sg/product/supreme-gold-1121-basmati-rice-5kg-13194415"
        product = structured.parse_product_page(fixture("fairprice_product.html"), url)
        self.assertEqual(
            (product.title, product.price, product.currency), ("Supreme Gold 1121 Basmati Rice", 17.2, "SGD")
        )
        self.assertTrue(product.in_stock)
        self.assertEqual(product.method, "json-ld")

    def test_cold_storage_server_components_payload(self) -> None:
        url = "https://coldstorage.com.sg/product/oatside-barista-blend-oat-milk-1l"
        product = structured.parse_product_page(fixture("coldstorage_product.html"), url)
        self.assertEqual(
            (product.title, product.price, product.method), ("Oatside Barista Blend Oat Milk 1L", 6.15, "next-rsc")
        )
        self.assertTrue(product.in_stock)

    def test_a_listing_finds_promotions_and_stock(self) -> None:
        found = structured.parse_listing(fixture("coldstorage_search.html"))
        self.assertEqual(len(found), 3)
        promo = found[1]
        self.assertEqual((promo.price, promo.regular_price), (9.8, 10.8))
        self.assertFalse(found[2].in_stock)

    def test_the_product_matching_the_url_wins(self) -> None:
        page = fixture("coldstorage_search.html")
        products = [p for value in structured.rsc_values(page) for p in structured.walk_products(value, "x")]
        picked = structured.pick_for_url(products, "https://coldstorage.com.sg/product/arla-organic-fresh-milk-2x1l")
        self.assertIsNotNone(picked)
        assert picked is not None
        self.assertEqual(picked.title, "Arla Organic Fresh Milk Bundle Pack 2 x 900ml")

    def test_opengraph_is_the_last_resort(self) -> None:
        page = (
            '<html><head><meta property="og:title" content="Tea &amp; Biscuits">'
            '<meta property="product:price:amount" content="12.50">'
            '<meta property="product:price:currency" content="myr"></head></html>'
        )
        product = structured.parse_product_page(page, "https://shop.example/p/1")
        self.assertEqual(
            (product.title, product.price, product.currency, product.method),
            ("Tea & Biscuits", 12.5, "MYR", "opengraph"),
        )

    def test_a_page_without_data_is_a_parse_error(self) -> None:
        with self.assertRaises(structured.ParseError):
            structured.parse_product_page("<html><body><p>RM 9.99</p></body></html>", "https://shop.example/p/1")

    def test_money_reads_text_and_numbers(self) -> None:
        cases = {"RM 7.99": 7.99, "1,299.00": 1299.0, "7,99": 7.99, 5: 5.0, "free": None, True: None, -1: None}
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(structured.money(raw), expected)


class MagentoTest(unittest.TestCase):
    def test_a_search_page_lists_every_price_box(self) -> None:
        found = structured.parse_listing(fixture("magento_search.html"))
        self.assertEqual(len(found), 4)
        self.assertEqual((found[1].title, found[1].price), ("Kirei Kirei Handwash 250ml Blooming Floral", 2.85))
        self.assertEqual(
            found[0].url, "https://www.venusbeauty.com.sg/kirei-kirei-handwash-refill-200ml-blooming-floral.html"
        )
        self.assertFalse(found[3].in_stock)  # shown as out of stock in the list

    def test_a_product_page_uses_the_add_to_cart_product_not_related_ones(self) -> None:
        product = structured.parse_product_page(fixture("magento_product.html"), "https://shop.example/p.html")
        self.assertEqual((product.price, product.regular_price, product.in_stock), (2.85, 3.5, True))
        self.assertEqual((product.external_id, product.method), ("2001", "magento-pricebox"))


class ShopifyTest(unittest.TestCase):
    def test_suggest_answer(self) -> None:
        found = structured.parse_shopify_suggest(json.loads(fixture("shopify_suggest.json")))
        first = found[0]
        self.assertEqual(
            (first.title, first.price, first.regular_price), ("MILKLAB FULL CREAM DAIRY MILK 1L", 7.99, 9.2)
        )
        self.assertEqual(first.url, "/products/milklab-full-cream-dairy-milk-1l")  # tracking parameters dropped
        self.assertIsNone(found[1].regular_price)  # compare_at 0.00 is not a promotion

    def test_product_js_prices_are_cents(self) -> None:
        data = {
            "id": 1,
            "title": "Example Milk 1L",
            "handle": "example-milk-1l",
            "available": True,
            "variants": [{"price": 799, "compare_at_price": 920, "available": False}],
        }
        product = structured.parse_shopify_product(data)
        self.assertEqual((product.price, product.regular_price, product.in_stock), (7.99, 9.2, False))
        with self.assertRaises(structured.ParseError):
            structured.parse_shopify_product({"title": "x", "variants": []})


class UnitsTest(unittest.TestCase):
    def test_pack_sizes(self) -> None:
        cases = {
            "Fresh Milk 1L": (1000.0, "ml"),
            "Ice Tea 24s x 250ml": (6000.0, "ml"),
            "Milk Bundle Pack 2 x 900ml": (1800.0, "ml"),
            "Soda 330ml x 12": (3960.0, "ml"),
            "Rice 5kg": (5000.0, "g"),
            "Bread 400g": (400.0, "g"),
            "Eggs 30s": (30.0, "pc"),
            "Underpads 10 per pack": (10.0, "pc"),
        }
        for text, (amount, unit) in cases.items():
            with self.subTest(text=text):
                self.assertEqual(units.parse_size(text), units.Size(amount, unit))
        self.assertIsNone(units.parse_size("Fresh vegetables"))

    def test_unit_prices(self) -> None:
        self.assertEqual(units.unit_price(10.0, units.parse_size("5kg")), (0.2, "100 g"))
        self.assertEqual(units.unit_price(6.0, units.parse_size("2 L")), (3.0, "L"))
        self.assertIsNone(units.unit_price(None, units.parse_size("1L")))
        self.assertEqual(units.parse_unit_price_text("0.65/pc"), (0.65, "pc"))
        self.assertEqual(units.parse_unit_price_text("0.3/100ml"), (3.0, "L"))


class BarcodeTest(unittest.TestCase):
    def test_only_a_valid_check_digit_is_a_barcode(self) -> None:
        self.assertEqual(structured.gtin("9556031159541"), "9556031159541")
        self.assertEqual(structured.gtin("036000291452"), "0036000291452")  # UPC-A compares as EAN-13
        self.assertEqual(structured.gtin("00036000291452"), "0036000291452")
        self.assertEqual(structured.gtin("96385074"), "96385074")
        for bad in ("9556031159542", "1105878", "013778-U", "0000000000000", None, True):
            self.assertEqual(structured.gtin(bad), "", bad)

    def test_a_json_ld_part_number_that_is_a_barcode(self) -> None:
        page = (
            '<script type="application/ld+json">{"@type":"Product","name":"Paste","mpn":"9556031159541",'
            '"offers":{"price":6.1}}</script>'
        )
        self.assertEqual(structured.parse_product_page(page, "https://shop.example/p").barcode, "9556031159541")

    def test_page_data_lists_barcodes(self) -> None:
        found = structured.product_from_dict(
            {"name": "Paste", "price": 6.1, "barcodes": ["9556031159534"]}, "next-data"
        )
        assert found is not None
        self.assertEqual(found.barcode, "9556031159534")

    def test_a_magento_picture_named_after_the_barcode(self) -> None:
        page = (
            '<meta property="product:price:amount" content="3.65"><meta property="og:image" '
            'content="https://shop.example/media/catalog/product/cache/ab12/9/5/9556031159541-1.jpg">'
        )
        self.assertEqual(structured.parse_product_page(page, "https://shop.example/p").barcode, "9556031159541")

    def test_a_placeholder_picture_named_first_is_skipped(self) -> None:
        page = (
            '<meta property="product:price:amount" content="6.80">'
            '<meta property="og:image" content="https://shop.example/images/placeholder/.jpg"/>'
            '<meta property="og:image" content="https://shop.example/media/catalog/product/4/9/4902430504560_1_.jpg" />'
        )
        self.assertEqual(structured.parse_product_page(page, "https://shop.example/p").barcode, "4902430504560")

    def test_a_shopify_variant_barcode(self) -> None:
        data = {"title": "Milk", "variants": [{"price": 749, "barcode": "9556031159541"}]}
        self.assertEqual(structured.parse_shopify_product(data).barcode, "9556031159541")


if __name__ == "__main__":
    unittest.main()
