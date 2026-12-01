"""The vendors (11 presets plus the user's own) and how each one is read.

Every adapter prefers a JSON API or the page's structured data (see
``structured.py``) and goes through ``net.Polite`` (robots.txt, spacing,
budgets). What each preset uses was checked against the live sites:

* Village Grocer (Bites) and Jaya Grocer: Shopify ``/search/suggest.json`` to
  search, ``/products/<handle>.js`` to refresh a product; one host per outlet.
* Cold Storage: the Next.js page data of ``/search`` and ``/product/<slug>``.
* FairPrice: schema.org JSON-LD on ``/product/...`` pages (its site search is
  disallowed by robots.txt, so products are added by URL).
* Lotus's: product pages by URL (``/api/`` is disallowed by robots.txt).
* Sheng Siong: the site's own Meteor DDP methods over its websocket.
* Venus Beauty (SG, Magento): the price boxes of its search and product pages.
* AEON (myAEON2go): product pages by URL; the site currently answers automated
  clients with a bot-protection wall (DataDome), which the panel reports as
  Blocked. The app does not try to get past it: enter the price by hand.
* Mydin, Giant Malaysia and Giant Singapore (``MANUAL_ONLY``): checked against the live sites, none
  serves prices a plain request can read (a script-rendered storefront, a promotions site and a
  storefront that answers product pages with a 404 to automated clients). They are kept as stores so
  their prices can be entered by hand next to the others; a vendor that starts publishing JSON-LD
  can be moved out of ``MANUAL_ONLY``.
"""

from __future__ import annotations

import contextlib
import json
import logging
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Protocol
from urllib.parse import quote, urljoin, urlsplit

import net
import structured
from db import Vendor, VendorSpec
from structured import ParseError, ProductData

_LOGGER = logging.getLogger(__name__)

SEARCH_LIMIT = 10
MAX_QUERY = 80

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
    VendorSpec("mydin", "Mydin", "MY", "productpage", "https://mydin.my", preset=True),
    VendorSpec("giant-my", "Giant (Malaysia)", "MY", "productpage", "https://www.giant.com.my", preset=True),
    VendorSpec("fairprice", "FairPrice", "SG", "productpage", "https://www.fairprice.com.sg", preset=True),
    VendorSpec(
        "cold-storage", "Cold Storage", "SG", "productpage", "https://coldstorage.com.sg", can_search=True, preset=True
    ),
    VendorSpec(
        "sheng-siong", "Sheng Siong", "SG", "shengsiong", "https://shengsiong.com.sg", can_search=True, preset=True
    ),
    VendorSpec("giant-sg", "Giant (Singapore)", "SG", "productpage", "https://giant.sg", preset=True),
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
# Stores whose pages carry no price data a plain request can read: prices are entered by hand.
MANUAL_ONLY = frozenset({"mydin", "giant-my", "giant-sg"})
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
PRODUCT_PATH = {"cold-storage": "/product/{slug}", "sheng-siong": "/product/{slug}"}
ADAPTERS = ("shopify", "productpage", "shengsiong")


class VendorError(RuntimeError):
    """A vendor answer that is not what its adapter expects (the site changed)."""

    kind = "changed"


@dataclass(frozen=True, slots=True)
class Health:
    status: str  # ok | blocked | changed | down | rate_limited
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


def host_matches(vendor: Vendor, url: str) -> bool:
    """Whether ``url`` is on this vendor's site (any outlet of it)."""

    host = (urlsplit(url).hostname or "").lower()
    base = (urlsplit(vendor.base_url).hostname or "").lower().removeprefix("www.")
    return bool(base) and (host == base or host.endswith("." + base))


def _health_from(err: Exception) -> Health:
    kind = getattr(err, "kind", "down")
    return Health(kind if kind in {"blocked", "changed", "down", "rate_limited", "gone"} else "down", str(err))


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

    def probe(self, client: net.Polite, vendor: Vendor) -> Health:  # noqa: PLR0911 - one answer per outcome
        if vendor.key in MANUAL_ONLY:
            return Health("unchecked", "No readable price data on this site; enter prices by hand on its product URLs")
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
        return rank(
            [replace(p, url=absolute(vendor, p.url)) for p in self._suggest(client, store_base(vendor), query)], query
        )

    def fetch(self, client: net.Polite, vendor: Vendor, url: str) -> ProductData:
        parts = urlsplit(url)
        match = _SHOPIFY_PRODUCT.search(parts.path)
        if not match:
            return ProductPageAdapter().fetch(client, vendor, url)
        handle = match.group(1).lower()
        base = f"https://{parts.netloc}"
        for product in self._suggest(client, base, handle.replace("-", " ")):
            if product.url.rstrip("/").rsplit("/", 1)[-1].lower() == handle:
                return replace(product, url=url)
        try:  # not found by its handle: the product's own JSON
            answer = client.request(f"{base}/products/{match.group(1)}.js", accept="application/json")
            return replace(structured.parse_shopify_product(json.loads(answer.body)), url=url)
        except (ValueError, ParseError) as err:  # ValueError: not JSON
            _LOGGER.debug("Shopify .js of %s unreadable (%s); trying the product page", url, err)
        return ProductPageAdapter().fetch(client, vendor, url)

    def probe(self, client: net.Polite, vendor: Vendor) -> Health:
        try:
            found = self.search(client, vendor, "milk")
        except (net.NetError, VendorError) as err:
            return _health_from(err)
        if not found:
            return Health("changed", "The store's search answered, but listed no products for 'milk'")
        return Health("ok", f"Search works ({len(found)} products for 'milk')")


# -- Sheng Siong (Meteor DDP) ------------------------------------------------------------------------------
type DdpCall = Callable[[str, str, list[object]], object]

_EMPTY_FILTER: dict[str, object] = {"slug": "", "category": {"slug": ""}}


def _search_params(query: str, limit: int) -> list[object]:
    filters = {
        "categoryFilter": {"slugs": []},
        "campaignPageFilter": dict(_EMPTY_FILTER),
        "shoppingListFilter": {**_EMPTY_FILTER, "search": {"slug": ""}, "showKeptForLater": False},
        "searchFilter": {"slug": query, "category": {"slug": ""}},
        "preOrderCampaignFilter": dict(_EMPTY_FILTER),
        "ecommPromotionFilter": {"active": False, "category": {"slug": ""}},
    }
    misc: dict[str, object] = {
        name: {"slugs": []}
        for name in ("brands", "prices", "countryOfOrigins", "dietaryHabits", "tags", "promotionTypes")
    }
    misc["sortBy"] = {"slug": ""}
    return [filters, misc, 1, limit]


def _ws_failure(host: str, err: BaseException) -> net.NetError:
    """A websocket failure as a short message: never the answer's body (it can echo the client's IP)."""

    text = str(err)
    for marker, name in net.BOT_WALLS:
        if marker.decode() in text:
            return net.Blocked(f"{host} answered with {name}; this app does not try to get past it")
    first = text.split(" -+-+- ", 1)[0].splitlines()[0] if text else type(err).__name__
    return net.NetError(f"{host} could not be reached: {first[:160]}")


def _handshake(ws: object) -> None:
    """DDP ``connect`` until ``connected`` (raises VendorError)."""

    ws.send(json.dumps({"msg": "connect", "version": "1", "support": ["1"]}))  # type: ignore[attr-defined]
    for _ in range(50):
        message = json.loads(ws.recv())  # type: ignore[attr-defined]
        if message.get("msg") == "ping":
            ws.send(json.dumps({"msg": "pong"}))  # type: ignore[attr-defined]
        elif message.get("msg") == "failed":
            raise VendorError("The site refused the connection protocol")
        elif message.get("msg") == "connected":
            return
    raise VendorError("The site did not complete the connection")


def _result(ws: object, call_id: str, method: str) -> object:
    """Wait for the answer to one method call (raises VendorError for the site's own error)."""

    for _ in range(500):
        message = json.loads(ws.recv())  # type: ignore[attr-defined]
        if message.get("msg") == "ping":
            ws.send(json.dumps({"msg": "pong"}))  # type: ignore[attr-defined]
        elif message.get("msg") == "result" and message.get("id") == call_id:
            if message.get("error"):
                error = message["error"]
                reason = error.get("reason") if isinstance(error, dict) else error
                raise VendorError(f"The site's {method} failed: {str(reason)[:160]}")
            result: object = message.get("result")
            return result
    raise VendorError(f"No answer to {method}")


class _DdpSession:
    """One open DDP connection to a host, reused for the calls of a run (fewer connections, as a browser does)."""

    IDLE_SECONDS = 90.0

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.ws: object | None = None
        self.host = ""
        self.used = 0.0
        self.counter = 0

    def close(self) -> None:
        if self.ws is not None:
            with contextlib.suppress(Exception):  # closing a socket that is already gone
                self.ws.close()  # type: ignore[attr-defined]
        self.ws = None

    def _connect(self, client: net.Polite, base: str, host: str) -> object:
        import websocket  # noqa: PLC0415 - only this vendor needs it  # type: ignore[import-untyped]

        try:
            ws = websocket.create_connection(
                f"wss://{host}/websocket",
                timeout=client.timeout,
                header=[f"User-Agent: {client.user_agent}"],
                origin=base,
            )
        except Exception as err:
            raise _ws_failure(host, err) from err
        try:
            _handshake(ws)
        except BaseException:
            with contextlib.suppress(Exception):
                ws.close()
            raise
        return ws

    def call(self, client: net.Polite, base: str, method: str, params: list[object]) -> object:
        host = urlsplit(base).hostname or ""
        if not client.allowed(base + "/websocket"):
            raise net.Blocked(f"robots.txt of {host} does not allow /websocket")
        with self.lock:
            client.wait_turn(host)
            client._spend()  # a method call counts against the same budget
            if self.ws is not None and (self.host != host or client.clock() - self.used > self.IDLE_SECONDS):
                self.close()
            if self.ws is None:
                self.ws = self._connect(client, base, host)
                self.host = host
            self.counter += 1
            call_id = str(self.counter)
            try:
                self.ws.send(json.dumps({"msg": "method", "id": call_id, "method": method, "params": params}))  # type: ignore[attr-defined]
                answer = _result(self.ws, call_id, method)
            except (OSError, ValueError) as err:
                self.close()
                raise _ws_failure(host, err) from err
            except VendorError:
                self.close()
                raise
            self.used = client.clock()
            return answer


_SESSION = _DdpSession()


def ddp_call(client: net.Polite, base: str, method: str, params: list[object]) -> object:
    """One Meteor method call over the site's websocket (the connection is kept for the next call)."""

    return _SESSION.call(client, base, method, params)


class ShengSiongAdapter:
    """Sheng Siong's own DDP methods: Products.getByAllSlugs (search) and Products.getOneByIdOrSlug."""

    def __init__(self, call: Callable[[net.Polite, str, str, list[object]], object] = ddp_call) -> None:
        self.call = call

    def _product(self, vendor: Vendor, row: object) -> ProductData | None:
        if not isinstance(row, dict) or row.get("isArchived") or row.get("listingOnEcomm") is False:
            return None
        product = structured.product_from_dict(row, "meteor-ddp")
        if product is None:
            return None
        unit = row.get("unitPricePer100")
        uom = str(row.get("unitPriceUom") or "")
        unit_text = f"{unit}/{uom}" if isinstance(unit, int | float) and uom else ""
        return replace(product, url=absolute(vendor, str(row.get("slug") or "")), unit_price_text=unit_text)

    def search(self, client: net.Polite, vendor: Vendor, query: str) -> list[ProductData]:
        rows = self.call(
            client, store_base(vendor), "Products.getByAllSlugs", _search_params(_clean_query(query), SEARCH_LIMIT)
        )
        if not isinstance(rows, list):
            raise VendorError("The product search answered something unexpected")
        return rank([p for p in (self._product(vendor, r) for r in rows) if p is not None], query)

    def fetch(self, client: net.Polite, vendor: Vendor, url: str) -> ProductData:
        slug = urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1]
        if not slug:
            raise ParseError("The URL does not name a product")
        row = self.call(client, store_base(vendor), "Products.getOneByIdOrSlug", [slug, "", {"slug": ""}, None])
        product = self._product(vendor, row)
        if product is None:
            raise net.Gone("The product is no longer listed")
        return replace(product, url=url)

    def probe(self, client: net.Polite, vendor: Vendor) -> Health:
        try:
            found = self.search(client, vendor, "milk")
        except (net.NetError, VendorError) as err:
            return _health_from(err)
        if not found:
            return Health("changed", "The product search answered, but listed no products for 'milk'")
        return Health("ok", f"Search works ({len(found)} products for 'milk')")


def adapter_for(vendor: Vendor) -> Adapter:
    if vendor.adapter == "shopify":
        return ShopifyAdapter()
    if vendor.adapter == "shengsiong":
        return ShengSiongAdapter()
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
