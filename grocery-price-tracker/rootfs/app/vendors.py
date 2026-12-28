"""The vendors (9 presets plus the user's own) and how each one is read.

Every adapter prefers a JSON API or the page's structured data (see
``structured.py``) and goes through ``net.Polite`` (robots.txt, spacing,
budgets). What each preset uses was checked against the live sites:

* Village Grocer (Bites) and Jaya Grocer: Shopify ``/search/suggest.json`` to
  search, ``/products/<handle>.js`` to refresh a product; one host per outlet.
* Cold Storage: the Next.js page data of ``/search`` and ``/product/<slug>``.
* FairPrice: schema.org JSON-LD on ``/product/...`` pages (its site search is
  disallowed by robots.txt, so products are added by URL).
* Lotus's: product pages by URL (``/api/`` is disallowed by robots.txt).
* The Meat Club (SG): Shopify, like Village Grocer and Jaya Grocer.
* Venus Beauty (SG, Magento): the price boxes of its search and product pages.
* AEON (myAEON2go): product pages by URL; the site currently answers automated
  clients with a bot-protection wall (DataDome), which the panel reports as
  Blocked. The app does not try to get past it: enter the price by hand.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, replace
from typing import Protocol
from urllib.parse import parse_qsl, quote, urlencode, urljoin, urlsplit, urlunsplit

import net
import structured
from db import Vendor, VendorSpec
from structured import ParseError, ProductData

_LOGGER = logging.getLogger(__name__)

SEARCH_LIMIT = 10
MAX_QUERY = 80
SHORT_QUERY_WORDS = 4
TRACKING_PARAMS = frozenset({"_pos", "_sid", "_ss", "_psq", "_psid", "_fid", "fbclid", "gclid"})

PRESETS: tuple[VendorSpec, ...] = (
    VendorSpec("lotuss", "Lotus's", "MY", "productpage", "https://www.lotuss.com.my", preset=True),
    VendorSpec(
        "village-grocer",
        "Village Grocer (Bites)",
        "MY",
        "shopify",
        "https://www.bites.com.my",
        can_search=True,
        preset=True,
    ),
    VendorSpec(
        "jaya-grocer", "Jaya Grocer", "MY", "shopify", "https://www.jayagrocer.com", can_search=True, preset=True
    ),
    VendorSpec("aeon", "AEON (myAEON2go)", "MY", "productpage", "https://myaeon2go.com", preset=True),
    VendorSpec("fairprice", "FairPrice", "SG", "productpage", "https://www.fairprice.com.sg", preset=True),
    VendorSpec(
        "cold-storage", "Cold Storage", "SG", "productpage", "https://coldstorage.com.sg", can_search=True, preset=True
    ),
    VendorSpec(
        "meat-club", "The Meat Club", "SG", "shopify", "https://themeatclub.com.sg", can_search=True, preset=True
    ),
    VendorSpec(
        "venus-beauty",
        "Venus Beauty",
        "SG",
        "productpage",
        "https://www.venusbeauty.com.sg",
        can_search=True,
        preset=True,
    ),
)


@dataclass(frozen=True, slots=True)
class RetryRule:
    """How one web page is retried after a transient failure (the store's own Retry-After always wins)."""

    default_wait: float  # seconds to wait when a 429 names no time
    max_in_run_wait: float  # a wait up to this is waited out now; a longer one is only scheduled
    tries: int  # reads of one URL per run, the first included
    down_wait: float  # seconds before the one retry of a network error / 5xx (0: none)


DEFAULT_RETRY_RULE = RetryRule(300, 300, 2, 60)
RETRY_RULES: dict[str, RetryRule] = {
    "jaya-grocer": RetryRule(120, 180, 3, 60),  # Shopify: 429 fast, usually without a header
    "village-grocer": RetryRule(120, 180, 3, 60),
    "meat-club": RetryRule(120, 180, 3, 60),
    "cold-storage": RetryRule(90, 180, 3, 60),
    "fairprice": RetryRule(120, 180, 2, 60),
    "venus-beauty": RetryRule(60, 120, 3, 60),
    "lotuss": RetryRule(300, 300, 1, 0),  # strict; one read per run
    "aeon": RetryRule(300, 0, 1, 0),  # DataDome wall: blocked, never retried
}


def retry_rule(vendor: Vendor) -> RetryRule:
    return RETRY_RULES.get(vendor.key, DEFAULT_RETRY_RULE)


# Presets that were shipped once and withdrawn (their sites cannot be read): removed when unused.
RETIRED_PRESETS = ("mydin", "giant-my", "giant-sg")
# Withdrawn on purpose, with their product URLs: Imperva walls Sheng Siong, and the app does not try to get past it.
PURGED_PRESETS = ("sheng-siong",)
# Outlets with their own storefront host (picked in the panel). Postcodes alone do not pick one:
# the sites resolve them in the browser.
OUTLETS: dict[str, tuple[tuple[str, str], ...]] = {
    "village-grocer": tuple(
        (f"https://{code}.bites.com.my", label)
        for code, label in (
            ("www", "Default store"),
            ("vdj", "vdj"),
            ("vec", "vec"),
            ("vfa", "vfa"),
            ("vgg", "vgg"),
            ("vgo", "vgo"),
            ("vgw", "vgw"),
            ("vhs", "vhs"),
            ("vic", "vic"),
            ("vkg", "vkg"),
            ("vpm", "vpm"),
            ("vqw", "vqw"),
            ("vsj", "vsj"),
            ("vsk", "vsk"),
            ("vts", "vts"),
        )
    ),
    "jaya-grocer": tuple(
        (f"https://{code}.jayagrocer.com", label)
        for code, label in (
            ("www", "Kuala Lumpur (default)"),
            ("klec", "klec"),
            ("jgut", "Petaling Jaya"),
            ("jgsj", "Subang Jaya"),
            ("jgbj", "Shah Alam"),
            ("jgcj", "Cyberjaya"),
            ("jggp", "Penang"),
        )
    ),
}
# Search pages whose Next.js data lists products: vendor key -> URL template.
LISTING_SEARCH = {
    "cold-storage": "{base}/search?q={q}",
    "venus-beauty": "{base}/catalogsearch/result/?q={q}",  # Magento: price boxes in the result list
}
PRODUCT_PATH = {"cold-storage": "/product/{slug}"}
ADAPTERS = ("shopify", "productpage")


class VendorError(RuntimeError):
    """A vendor answer that is not what its adapter expects (the site changed)."""

    kind = "changed"


@dataclass(frozen=True, slots=True)
class Health:
    status: str  # ok | blocked | changed | down | rate_limited | gone | budget
    reason: str


class Adapter(Protocol):
    def search(self, client: net.Polite, vendor: Vendor, query: str) -> list[ProductData]:
        """Products matching ``query`` (empty when the vendor has no search)."""

    def fetch(self, client: net.Polite, vendor: Vendor, url: str) -> ProductData:
        """The product at ``url`` (raises net.NetError, ParseError or VendorError)."""

    def probe(self, client: net.Polite, vendor: Vendor) -> Health:
        """Whether the vendor can be read right now."""


def store_base(vendor: Vendor) -> str:
    """The storefront the vendor is read from: its outlet when one is chosen, else its base address."""

    return (vendor.outlet or vendor.base_url).rstrip("/")


def absolute(vendor: Vendor, url: str) -> str:
    """``url`` made absolute on the vendor's storefront (and without tracking parameters)."""

    if not url:
        return ""
    if url.startswith("https://"):
        return url
    path = url if url.startswith("/") else PRODUCT_PATH.get(vendor.key, "/product/{slug}").format(slug=url)
    return urljoin(store_base(vendor) + "/", path.lstrip("/"))


def clean_url(url: str) -> str:
    """``url`` without the tracking parameters a shop's search or an advert adds (others may name the product)."""

    parts = urlsplit(url)
    if not parts.query:
        return url
    kept = [
        (name, value)
        for name, value in parse_qsl(parts.query, keep_blank_values=True)
        if name not in TRACKING_PARAMS and not name.startswith("utm_")
    ]
    return urlunsplit(parts._replace(query=urlencode(kept)))


def host_matches(vendor: Vendor, url: str) -> bool:
    """Whether ``url`` is on this vendor's site (any outlet of it)."""

    host = (urlsplit(url).hostname or "").lower()
    base = (urlsplit(vendor.base_url).hostname or "").lower().removeprefix("www.")
    return bool(base) and (host == base or host.endswith("." + base))


def _health_from(err: Exception) -> Health:
    kind = getattr(err, "kind", "down")
    return Health(
        kind if kind in {"blocked", "changed", "down", "rate_limited", "gone", "budget"} else "down", str(err)
    )


def _clean_query(query: str) -> str:
    return re.sub(r"\s+", " ", query).strip()[:MAX_QUERY]


def rank(products: list[ProductData], query: str, limit: int = SEARCH_LIMIT) -> list[ProductData]:
    """The products whose names share the most words with ``query`` first (shops list promotions first)."""

    words = {w for w in re.findall(r"[a-z0-9]+", query.lower()) if len(w) > 1}
    if not words:
        return products[:limit]

    def score(product: ProductData) -> int:
        title = set(re.findall(r"[a-z0-9]+", product.title.lower()))
        return len(words & title)

    scored = sorted(enumerate(products), key=lambda pair: (-score(pair[1]), pair[0]))
    best = [p for _i, p in scored]
    matching = [p for p in best if score(p) > 0]
    return (matching or best)[:limit]


# -- Product pages (JSON-LD / Next.js data / OpenGraph) -------------------------------------------------
class ProductPageAdapter:
    """Any shop whose product pages carry structured data; optional search through a listing page."""

    def fetch(self, client: net.Polite, vendor: Vendor, url: str) -> ProductData:  # noqa: ARG002 - Adapter signature
        page = client.request(url, accept="text/html")
        product = structured.parse_product_page(page.text(), url)
        return replace(product, url=url)

    def search(self, client: net.Polite, vendor: Vendor, query: str) -> list[ProductData]:
        template = LISTING_SEARCH.get(vendor.key)
        if not template:
            return []
        url = template.format(base=store_base(vendor), q=quote(_clean_query(query)))
        page = client.request(url, accept="text/html")
        found = structured.parse_listing(page.text())
        return rank([replace(p, url=absolute(vendor, p.url)) for p in found if p.url], query)

    def probe(self, client: net.Polite, vendor: Vendor) -> Health:
        try:
            if not client.allowed(store_base(vendor) + "/"):
                return Health("blocked", "robots.txt does not allow this app on the site")
            client.request(store_base(vendor) + "/", accept="text/html")
        except net.NetError as err:
            return _health_from(err)
        if LISTING_SEARCH.get(vendor.key):
            try:
                if not self.search(client, vendor, "milk"):
                    return Health("changed", "The search page no longer lists products in its page data")
            except (net.NetError, ParseError) as err:
                return _health_from(err)
            return Health("ok", "Search and product pages readable")
        return Health("ok", "Product pages readable; add products by URL")


# -- Shopify ---------------------------------------------------------------------------------------------
_SHOPIFY_PRODUCT = re.compile(r"/products/([A-Za-z0-9%._-]+)")


class ShopifyAdapter:
    """Shopify storefronts: ``search/suggest.json`` to search and to refresh, ``products/<handle>.js`` as a fallback.

    Refreshing through the search API matches the product by its handle; storefronts
    rate-limit the per-product ``.js`` endpoint much sooner than their search.
    """

    def _suggest(self, client: net.Polite, base: str, query: str) -> list[ProductData]:
        url = (
            f"{base}/search/suggest.json?q={quote(_clean_query(query))}"
            f"&resources[type]=product&resources[limit]={SEARCH_LIMIT}"
        )
        answer = client.request(url, accept="application/json")
        try:
            data = json.loads(answer.body)
        except ValueError as err:
            raise VendorError("The store's search did not answer JSON") from err
        return structured.parse_shopify_suggest(data)

    def search(self, client: net.Polite, vendor: Vendor, query: str) -> list[ProductData]:
        found = self._suggest(client, store_base(vendor), query)
        return rank([replace(p, url=clean_url(absolute(vendor, p.url))) for p in found], query)

    def fetch(self, client: net.Polite, vendor: Vendor, url: str) -> ProductData:
        parts = urlsplit(url)
        match = _SHOPIFY_PRODUCT.search(parts.path)
        if not match:
            return ProductPageAdapter().fetch(client, vendor, url)
        handle = match.group(1).lower()
        base = f"https://{parts.netloc}"
        words = handle.split("-")
        # sizes and Shopify's "-1" suffixes are often not in the title, so a shorter second search may find it
        short = [w for w in words if not any(c.isdigit() for c in w)][:SHORT_QUERY_WORDS]
        for query in dict.fromkeys((" ".join(words), " ".join(short))):
            if not query:
                continue
            for product in self._suggest(client, base, query):
                if urlsplit(product.url).path.rstrip("/").rsplit("/", 1)[-1].lower() == handle:
                    return replace(product, url=url)
        # Not found by its handle. The page comes first: a delisted product answers 404 there, while the
        # ``.js`` endpoint usually answers 429 and would hide that the product is gone.
        page = client.request(url, accept="text/html")
        try:  # the product's own JSON: the page's data can show the price before a promotion
            answer = client.request(f"{base}/products/{match.group(1)}.js", accept="application/json")
            return replace(structured.parse_shopify_product(json.loads(answer.body)), url=url)
        except (ValueError, ParseError) as err:  # ValueError: not JSON
            _LOGGER.debug("Shopify .js of %s unreadable (%s); reading the product page", url, err)
        return replace(structured.parse_product_page(page.text(), url), url=url)

    def probe(self, client: net.Polite, vendor: Vendor) -> Health:
        try:
            found = self.search(client, vendor, "milk")
        except (net.NetError, VendorError) as err:
            return _health_from(err)
        if not found:
            return Health("changed", "The store's search answered, but listed no products for 'milk'")
        return Health("ok", f"Search works ({len(found)} products for 'milk')")


def adapter_for(vendor: Vendor) -> Adapter:
    if vendor.adapter == "shopify":
        return ShopifyAdapter()
    return ProductPageAdapter()


def detect_adapter(client: net.Polite, url: str) -> str:
    """For a custom vendor: "shopify" when the site answers Shopify's product JSON, else "productpage"."""

    parts = urlsplit(url)
    match = _SHOPIFY_PRODUCT.search(parts.path)
    if not match:
        return "productpage"
    try:
        answer = client.request(f"https://{parts.netloc}/products/{match.group(1)}.js", accept="application/json")
        structured.parse_shopify_product(json.loads(answer.body))
    except (net.NetError, ValueError, ParseError):
        return "productpage"
    return "shopify"
