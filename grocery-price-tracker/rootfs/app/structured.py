"""Read prices from the data a page carries for machines, never from its layout.

In order of preference: a vendor's JSON answer, Shopify's product ``.js``,
schema.org JSON-LD ``Product``/``Offer``, Next.js page data (``__NEXT_DATA__``
or the React Server Components payload) and OpenGraph ``product:price``. These
change far less often than the HTML around them, so a redesign rarely breaks
parsing. All functions are pure: bytes or text in, :class:`ProductData` out.
"""

from __future__ import annotations

import html as html_lib
import json
import re
from collections.abc import Iterator
from dataclasses import dataclass, replace
from urllib.parse import urlsplit

MAX_WALK = 20000  # nodes looked at in one page's data
_LD_JSON = re.compile(r"<script[^>]+type=[\"']application/ld\+json[\"'][^>]*>(.*?)</script>", re.IGNORECASE | re.DOTALL)
_NEXT_DATA = re.compile(r"<script[^>]+id=[\"']__NEXT_DATA__[\"'][^>]*>(.*?)</script>", re.IGNORECASE | re.DOTALL)
_RSC_PUSH = re.compile(r"self\.__next_f\.push\(\[1,\s*(\"(?:[^\"\\]|\\.)*\")\]\)", re.DOTALL)
_RSC_LINE = re.compile(r"^([0-9a-zA-Z]+):(.*)$")
_META = re.compile(r"<meta\s+([^>]+)>", re.IGNORECASE)
_ATTR = re.compile(r"([a-zA-Z:_-]+)\s*=\s*(\"[^\"]*\"|'[^']*')")
_TITLE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_MONEY = re.compile(r"-?\d+(?:[.,]\d+)?")

NAME_KEYS = ("name", "title", "productName", "product_name", "displayName")
PRICE_KEYS = (
    "final_price",
    "finalPrice",
    "promoPrice",
    "promo_price",
    "salePrice",
    "sale_price",
    "sellingPrice",
    "specialPrice",
    "price",
)
REGULAR_KEYS = (
    "prevPrice",
    "compare_at_price",
    "compareAtPrice",
    "regularPrice",
    "regular_price",
    "originalPrice",
    "listPrice",
    "mrp",
)
ID_KEYS = ("productId", "product_id", "clientItemId", "sku", "id", "_id")
BARCODE_KEYS = ("barcodes", "barcode", "gtin14", "gtin13", "gtin12", "gtin8", "gtin", "ean", "upc")
GTIN_LENGTHS = (8, 12, 13, 14)
# Magento shops often name a product's main picture after its barcode
_IMAGE_BARCODE = re.compile(r"/media/catalog/product/(?:[^\"'?]*/)?(\d{12,14})(?!\d)[^/\"'?]*\.(?:jpe?g|png|webp)")


@dataclass(frozen=True, slots=True)
class ProductData:
    """What a vendor says about one product (any field may be missing)."""

    title: str = ""
    price: float | None = None  # what you pay now (the promo price when there is one)
    regular_price: float | None = None  # the price before a promotion
    currency: str = ""
    in_stock: bool | None = None
    size_text: str = ""
    unit_price_text: str = ""
    external_id: str = ""
    url: str = ""
    method: str = ""  # which reader found it
    barcode: str = ""  # a checked GTIN (UPC / EAN), "" when the shop publishes none

    @property
    def ok(self) -> bool:
        return self.price is not None and self.price > 0


class ParseError(ValueError):
    """Nothing in the page looks like a product with a price."""


def money(value: object) -> float | None:
    """A price from a number or a text such as "RM 7.99" or "17.20" (None when it is not one)."""

    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        number = float(value)
    elif isinstance(value, str):
        match = _MONEY.search(value.replace(",", "") if value.count(",") and "." in value else value)
        if not match:
            return None
        number = float(match.group(0).replace(",", "."))
    else:
        return None
    return round(number, 4) if number >= 0 else None


def gtin(value: object) -> str:
    """``value`` as a barcode with a valid check digit ("" otherwise). UPC-A and GTIN-14 compare as EAN-13."""

    if not isinstance(value, str | int) or isinstance(value, bool):
        return ""
    digits = str(value).strip().replace(" ", "").replace("-", "")
    if len(digits) not in GTIN_LENGTHS or not (digits.isascii() and digits.isdigit()) or not int(digits):
        return ""
    if sum(int(d) * (3 if index % 2 else 1) for index, d in enumerate(reversed(digits))) % 10:
        return ""
    if len(digits) == 12:  # noqa: PLR2004 - UPC-A
        return "0" + digits
    return digits[1:] if len(digits) == 14 and digits.startswith("0") else digits  # noqa: PLR2004 - GTIN-14


def _barcode(node: dict[str, object], keys: tuple[str, ...] = BARCODE_KEYS) -> str:
    for key in keys:
        value = node.get(key)
        for candidate in value if isinstance(value, list) else [value]:
            found = gtin(candidate)
            if found:
                return found
    return ""


def _text(value: object) -> str:
    if isinstance(value, str):
        return html_lib.unescape(value).strip()
    if isinstance(value, int | float) and not isinstance(value, bool):
        return str(value)
    return ""


def _availability(value: object) -> bool | None:
    if isinstance(value, bool):
        return value
    text = _text(value).lower()
    if not text:
        return None
    if any(word in text for word in ("outofstock", "out of stock", "soldout", "sold out", "discontinued")):
        return False
    if any(word in text for word in ("instock", "in stock", "limitedavailability", "available", "preorder")):
        return True
    return None


# -- JSON-LD ---------------------------------------------------------------------------------------
def _ld_nodes(value: object) -> Iterator[dict[str, object]]:
    if isinstance(value, list):
        for item in value:
            yield from _ld_nodes(item)
    elif isinstance(value, dict):
        yield value
        graph = value.get("@graph")
        if graph is not None:
            yield from _ld_nodes(graph)


def _is_product(node: dict[str, object]) -> bool:
    kind = node.get("@type")
    kinds = kind if isinstance(kind, list) else [kind]
    return any(isinstance(k, str) and k.lower() in {"product", "productgroup", "individualproduct"} for k in kinds)


def parse_jsonld(page: str) -> ProductData | None:
    """The first schema.org Product with a price in the page's JSON-LD."""

    for block in _LD_JSON.findall(page):
        try:
            # raw_decode: some sites leave a stray brace after the object; the object itself is fine.
            data, _end = json.JSONDecoder().raw_decode(
                html_lib.unescape(block.strip()) if "&quot;" in block else block.strip()
            )
        except ValueError:
            continue
        for node in _ld_nodes(data):
            if not _is_product(node):
                continue
            offers = node.get("offers")
            offer_list = offers if isinstance(offers, list) else [offers]
            for offer in offer_list:
                if not isinstance(offer, dict):
                    continue
                price = money(offer.get("price", offer.get("lowPrice")))
                if price is None:
                    spec = offer.get("priceSpecification")
                    price = money(spec.get("price")) if isinstance(spec, dict) else None
                if price is None:
                    continue
                return ProductData(
                    title=_text(node.get("name")),
                    price=price,
                    currency=_text(offer.get("priceCurrency")).upper(),
                    in_stock=_availability(offer.get("availability")),
                    size_text=_text(node.get("size") or node.get("weight")),
                    external_id=_text(node.get("sku") or node.get("productID") or node.get("gtin13")),
                    url=_text(offer.get("url") or node.get("url")),
                    method="json-ld",
                    # mpn: some shops put the barcode there (the check digit rejects other part numbers)
                    barcode=_barcode(node, (*BARCODE_KEYS, "mpn")) or _barcode(offer),
                )
    return None


# -- OpenGraph ---------------------------------------------------------------------------------------
def parse_opengraph(page: str) -> ProductData | None:
    """``product:price:amount`` (or ``og:price:amount``) meta tags."""

    meta: dict[str, str] = {}
    for attrs in _META.findall(page):
        found = {k.lower(): v[1:-1] for k, v in _ATTR.findall(attrs)}
        key = (found.get("property") or found.get("name") or "").lower()
        if key and "content" in found:
            meta.setdefault(key, html_lib.unescape(found["content"]))
    price = money(meta.get("product:price:amount") or meta.get("og:price:amount"))
    if price is None:
        return None
    return ProductData(
        title=meta.get("og:title", ""),
        price=price,
        currency=(meta.get("product:price:currency") or meta.get("og:price:currency") or "").upper(),
        in_stock=_availability(meta.get("product:availability") or meta.get("og:availability")),
        method="opengraph",
    )


def page_title(page: str) -> str:
    match = _TITLE.search(page)
    return html_lib.unescape(re.sub(r"\s+", " ", match.group(1))).strip() if match else ""


# -- Next.js data ---------------------------------------------------------------------------------------
def next_data(page: str) -> object | None:
    """The ``__NEXT_DATA__`` JSON of a Next.js page (pages router)."""

    match = _NEXT_DATA.search(page)
    if not match:
        return None
    try:
        data: object = json.loads(match.group(1))
    except ValueError:
        return None
    return data


def rsc_values(page: str) -> list[object]:
    """The JSON values in a Next.js React Server Components payload (app router)."""

    chunks: list[str] = []
    for literal in _RSC_PUSH.findall(page):
        try:
            text = json.loads(literal)
        except ValueError:
            continue
        if isinstance(text, str):
            chunks.append(text)
    values: list[object] = []
    for line in "".join(chunks).splitlines():
        match = _RSC_LINE.match(line)
        if not match:
            continue
        body = match.group(2)
        if not body or body[0] not in "[{":
            continue
        try:
            values.append(json.loads(body))
        except ValueError:
            continue
    return values


def _first(node: dict[str, object], keys: tuple[str, ...]) -> object:
    for key in keys:
        if key in node and node[key] not in (None, "", "$undefined"):
            return node[key]
    return None


def _stock(node: dict[str, object]) -> bool | None:
    for key in ("has_stock", "hasStock", "available", "in_stock", "inStock", "isInStock"):
        value = node.get(key)
        if isinstance(value, bool):
            return value
    for key in ("isSoldOut", "soldOut", "is_sold_out", "outOfStock"):
        value = node.get(key)
        if isinstance(value, bool):
            return not value
    return _availability(node.get("inventoryStatus") or node.get("stockStatus") or node.get("availability"))


def product_from_dict(node: dict[str, object], method: str) -> ProductData | None:
    """A product-like mapping (name + price) as ProductData; None when it is not one."""

    title = _text(_first(node, NAME_KEYS))
    price_value = _first(node, PRICE_KEYS)
    if isinstance(price_value, dict):  # {"amount": 6.5} / {"value": ...}
        price_value = price_value.get("amount", price_value.get("value"))
    price = money(price_value)
    if not title or price is None or price <= 0:
        return None
    regular = money(_first(node, REGULAR_KEYS))
    plain = money(node.get("price"))
    if regular is None and plain is not None and plain > price:
        regular = plain
    if regular is not None and regular <= price:
        regular = None
    brand = node.get("brand")
    brand_name = _text(brand.get("name")) if isinstance(brand, dict) else _text(brand)
    if brand_name and brand_name.lower() not in title.lower():
        title = f"{brand_name} {title}"
    meta = node.get("metaData")
    unit_text = _text(meta.get("pricePerUnit")) if isinstance(meta, dict) else ""
    size = _text(node.get("packSize") or node.get("size") or node.get("displayUnit") or "")
    if not size and isinstance(meta, dict):
        size = _text(meta.get("DisplayUnit"))
    ident = _first(node, ID_KEYS)
    return ProductData(
        title=title,
        price=price,
        regular_price=regular,
        in_stock=_stock(node),
        size_text=size,
        unit_price_text=unit_text,
        external_id=_text(ident) if not isinstance(ident, dict) else "",
        url=_text(node.get("slug") or node.get("url") or node.get("handle")),
        method=method,
        barcode=_barcode(node),
    )


def walk_products(data: object, method: str) -> list[ProductData]:
    """Every product-like mapping anywhere in ``data`` (bounded), in document order."""

    found: list[ProductData] = []
    seen = 0
    stack: list[object] = [data]
    while stack and seen < MAX_WALK:
        node = stack.pop()
        seen += 1
        if isinstance(node, dict):
            product = product_from_dict(node, method)
            if product is not None:
                found.append(product)
            stack.extend(reversed(list(node.values())))
        elif isinstance(node, list):
            stack.extend(reversed(node))
    return found


def _slug_of(url: str) -> str:
    path = urlsplit(url).path.rstrip("/")
    return path.rsplit("/", 1)[-1].lower() if path else ""


def pick_for_url(products: list[ProductData], url: str) -> ProductData | None:
    """The product a product page is about: the one whose slug or id ends the URL, else the first."""

    if not products:
        return None
    slug = _slug_of(url)
    for product in products:
        candidate = _slug_of(product.url) if "/" in product.url else product.url.lower()
        if slug and (candidate == slug or (product.external_id and slug.endswith(product.external_id.lower()))):
            return product
    return products[0]


def parse_product_page(page: str, url: str) -> ProductData:
    """The product on a product page, from the most reliable source that has it (ParseError otherwise)."""

    found = parse_jsonld(page)
    if found is None:
        data = next_data(page)
        products = walk_products(data, "next-data") if data is not None else []
        if not products:
            products = [p for value in rsc_values(page) for p in walk_products(value, "next-rsc")]
        found = pick_for_url(products, url)
    if found is None:
        found = parse_opengraph(page)
    if found is None:
        found = parse_magento_product(page)
    if found is None or not found.ok:
        raise ParseError("No product price in the page's structured data")
    if not found.title:
        found = replace(found, title=page_title(page))
    if not found.barcode:
        found = replace(found, barcode=_image_barcode(page))
    return found


def _image_barcode(page: str) -> str:
    """The barcode in the file name of the page's own picture (``og:image``; a theme may name a placeholder first)."""

    for attrs in _META.findall(page):
        found = {k.lower(): v[1:-1] for k, v in _ATTR.findall(attrs)}
        if (found.get("property") or found.get("name") or "").lower() == "og:image":
            match = _IMAGE_BARCODE.search(found.get("content", ""))
            if match:
                return gtin(match.group(1))
    return ""


def parse_listing(page: str) -> list[ProductData]:
    """Every product with a price in a search or category page's structured data."""

    data = next_data(page)
    products = walk_products(data, "next-data") if data is not None else []
    if not products:
        products = [p for value in rsc_values(page) for p in walk_products(value, "next-rsc")]
    if not products:
        products = parse_magento_listing(page)
    unique: dict[str, ProductData] = {}
    for product in products:
        unique.setdefault(product.url or product.external_id or product.title, product)
    return list(unique.values())


# -- Shopify -------------------------------------------------------------------------------------------
def parse_shopify_product(data: object) -> ProductData:
    """A Shopify ``/products/<handle>.js`` answer (prices in cents)."""

    if not isinstance(data, dict):
        raise ParseError("Not a Shopify product")
    variants = data.get("variants")
    variant = next((v for v in variants if isinstance(v, dict)), {}) if isinstance(variants, list) else {}
    cents = variant.get("price", data.get("price"))
    compare = variant.get("compare_at_price", data.get("compare_at_price"))
    price = money(cents)
    if price is None or price <= 0:
        raise ParseError("The Shopify product has no price")
    regular = money(compare)
    price = round(price / 100, 2)
    regular = round(regular / 100, 2) if regular else None
    available = variant.get("available", data.get("available"))
    return ProductData(
        title=_text(data.get("title")),
        price=price,
        regular_price=regular if regular and regular > price else None,
        in_stock=available if isinstance(available, bool) else None,
        external_id=_text(data.get("id")),
        url=_text(data.get("url")) or f"/products/{_text(data.get('handle'))}",
        method="shopify-js",
        barcode=_barcode(variant, ("barcode",)),
    )


def parse_shopify_suggest(data: object) -> list[ProductData]:
    """A Shopify ``/search/suggest.json`` answer (prices as decimal text)."""

    if not isinstance(data, dict):
        return []
    resources = data.get("resources")
    results = resources.get("results") if isinstance(resources, dict) else None
    rows = results.get("products") if isinstance(results, dict) else None
    out: list[ProductData] = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        price = money(row.get("price"))
        if price is None or price <= 0:
            continue
        regular = money(row.get("compare_at_price_min"))
        url = _text(row.get("url")).split("?", 1)[0]
        available = row.get("available")
        out.append(
            ProductData(
                title=_text(row.get("title")),
                price=price,
                regular_price=regular if regular and regular > price else None,
                in_stock=available if isinstance(available, bool) else None,
                external_id=_text(row.get("id")),
                url=url,
                method="shopify-suggest",
            )
        )
    return out


# -- Magento 2 price boxes ----------------------------------------------------------------------------------
# Magento renders every price as ``data-price-amount`` + ``data-price-type`` (finalPrice / oldPrice) for its
# own price widgets; the attributes are the same in every Magento theme.
_MAGENTO_BOX = re.compile(r'data-price-box="product-id-(\d+)"')
_MAGENTO_PRICE = re.compile(r'data-price-amount="([\d.]+)"\s+data-price-type="(\w+)"')
_MAGENTO_FORM_ID = re.compile(r'name="product"\s+value="(\d+)"')
_MAGENTO_ITEM = re.compile(
    r'<a\s+href="(https://[^"]+)"[^>]*>\s*<strong\s+class="product-item-name">\s*'
    r'<span\s+class="product-item-link">([^<]+)</span>',
    re.DOTALL,
)
_META_CONTENT = r'<meta\s+property="{key}"\s+content="([^"]*)"'
MAGENTO_BOX_SPAN = 1500  # characters after a price box that still belong to it


def _magento_prices(page: str, start: int) -> tuple[float | None, float | None]:
    final = regular = None
    for amount, kind in _MAGENTO_PRICE.findall(page[start : start + MAGENTO_BOX_SPAN]):
        if kind == "finalPrice" and final is None:
            final = money(amount)
        elif kind == "oldPrice" and regular is None:
            regular = money(amount)
    if final is not None and regular is not None and regular <= final:
        regular = None
    return final, regular


def _magento_stock(chunk: str) -> bool | None:
    if re.search(r'class="stock\s+unavailable"|out-of-stock|Out of stock', chunk, re.IGNORECASE):
        return False
    if re.search(r'class="stock\s+available"', chunk):
        return True
    return None


def parse_magento_product(page: str) -> ProductData | None:
    """A Magento 2 product page: the price box of the product in its add-to-cart form."""

    if "data-price-box=" not in page:
        return None
    form = _MAGENTO_FORM_ID.search(page)
    boxes = {m.group(1): m.start() for m in reversed(list(_MAGENTO_BOX.finditer(page)))}
    product_id = form.group(1) if form and form.group(1) in boxes else next(iter(boxes), None)
    if product_id is None:
        return None
    final, regular = _magento_prices(page, boxes[product_id])
    if final is None:
        return None
    title_match = re.search(_META_CONTENT.format(key="og:title"), page)
    url_match = re.search(_META_CONTENT.format(key="og:url"), page)
    main = page[: boxes[product_id] + MAGENTO_BOX_SPAN]
    return ProductData(
        title=html_lib.unescape(title_match.group(1)).strip() if title_match else page_title(page),
        price=final,
        regular_price=regular,
        in_stock=_magento_stock(main[-4000:]),
        external_id=product_id,
        url=url_match.group(1) if url_match else "",
        method="magento-pricebox",
    )


def parse_magento_listing(page: str) -> list[ProductData]:
    """Every product of a Magento 2 search or category page (name, link and its price box)."""

    out: list[ProductData] = []
    items = list(_MAGENTO_ITEM.finditer(page))
    for index, match in enumerate(items):
        end = items[index + 1].start() if index + 1 < len(items) else len(page)
        chunk = page[match.end() : end]
        box = _MAGENTO_BOX.search(chunk)
        if box is None:
            continue
        final, regular = _magento_prices(chunk, box.start())
        if final is None:
            continue
        out.append(
            ProductData(
                title=html_lib.unescape(match.group(2)).strip(),
                price=final,
                regular_price=regular,
                in_stock=_magento_stock(chunk[: box.start() + MAGENTO_BOX_SPAN]),
                external_id=box.group(1),
                url=match.group(1),
                method="magento-pricebox",
            )
        )
    unique: dict[str, ProductData] = {}
    for product in out:
        unique.setdefault(product.url, product)
    return list(unique.values())
