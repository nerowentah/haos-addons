"""Grocery Price Tracker ingress panel: the view model, the CRUD forms and their actions."""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Sequence
from typing import TYPE_CHECKING

import compare
import structured
import units
from db import COUNTRIES, CURRENCY, SYMBOL, DatabaseError, InventoryRow, Item, Offer, Vendor, VendorSpec
from fx import KEEP_DAYS, Rates
from vendors import ADAPTERS, OUTLETS, host_matches
from webui import (
    PanelArgs,
    PanelError,
    badge,
    cell,
    chart,
    column,
    field,
    notice,
    option,
    stat,
    table,
    table_row,
)
from webui import action as button
from webui import toggle as switch

if TYPE_CHECKING:
    from main import App

TITLE = "Grocery Price Tracker"
STATUS_TEXT = {
    "ok": ("OK", "ok"),
    "unchecked": ("Not checked yet", "off"),
    "blocked": ("Blocked", "error"),
    "gone": ("Gone", "error"),
    "changed": ("Site changed", "warn"),
    "down": ("Unreachable", "warn"),
    "rate_limited": ("Slowed down", "warn"),
    "budget": ("Waiting", "off"),
}
LOCATIONS = ("Pantry", "Fridge", "Freezer", "Bathroom", "Laundry", "Other")
EXPIRY_SOON_DAYS = 3
MAX_ROWS = 200
# why a matrix cell has no price (N/A: no product page there)
PROBLEMS = {"blocked": "Blocked", "gone": "Gone", "changed": "Unreadable", "down": "Failed", "rate_limited": "Waiting"}
ITEM_ID = re.compile(r"\d{1,9}")
SHOWN_BASKET_STORES = 5
MAX_BULK_URLS = 40
COUNTRY_OPTIONS = [("MY", "Malaysia (RM)"), ("SG", "Singapore (S$)")]


def _money(currency: str, value: float | None) -> str:
    if value is None:
        return "-"
    return f"{SYMBOL.get(currency, currency)} {value:,.2f}"


def _other(currency: str) -> str:
    return CURRENCY["SG"] if currency == CURRENCY["MY"] else CURRENCY["MY"]


def _approx(rates: Rates | None, currency: str, value: float | None, to: str = "") -> str:
    """The price converted with the day's exchange rate ("≈ S$ 2.10"); "" without a rate."""

    target = to or _other(currency)
    if rates is None or value is None or target == currency:
        return ""
    converted = rates.convert(value, currency, target)
    return "" if converted is None else f"≈ {_money(target, converted)}"


def _subs(*parts: str) -> str:
    return " · ".join(p for p in parts if p)


def _unit(price: float | None, label: str, currency: str) -> str:
    return "" if price is None or not label else f"{_money(currency, price)} / {label}"


def _when(stamp: str | None) -> str:
    if not stamp:
        return "-"
    try:
        moment = dt.datetime.fromisoformat(stamp)
    except ValueError:
        return stamp
    if len(stamp) <= 10:  # noqa: PLR2004 - a plain date
        return f"{moment:%d %b}"
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=dt.UTC)
    return f"{moment.astimezone():%d %b %H:%M}"


def _qty(value: float) -> str:
    return f"{value:g}"


def _status(status: str, reason: str = "") -> dict[str, object]:
    text, tone = STATUS_TEXT.get(status, (status, "off"))
    return cell(text, sub=reason[:140], tone=tone)


def _id(args: PanelArgs, key: str = "id") -> int:
    return int(args.ident(key, ITEM_ID))


def _optional_id(args: PanelArgs, key: str) -> int | None:
    text = args.text(key, max_len=12)
    if not text:
        return None
    if not ITEM_ID.fullmatch(text):
        raise PanelError(f"{key} is not valid")
    return int(text)


# -- forms -------------------------------------------------------------------------------------------------
def _item_form(item: Item | None = None) -> list[dict[str, object]]:
    return [
        field("name", "Name", required=True, value=item.name if item else "", placeholder="Fresh milk 1L"),
        field("brand", "Brand", value=item.brand if item else ""),
        field("size", "Size", value=item.size if item else "", placeholder="1L, 500g, 10 pcs"),
        field("category", "Category", value=item.category if item else ""),
        field(
            "target_price",
            "Target price",
            "number",
            value=item.target_price if item else None,
            minimum=0,
            step=0.01,
            description="Notify when a price drops to this or below (optional)",
        ),
        field("to_buy_qty", "To buy", "number", value=item.to_buy_qty if item else 0, minimum=0, step=1),
        field("notes", "Notes", "textarea", value=item.notes if item else ""),
    ]


def _urls_field(*, required: bool = True, label: str = "Product page addresses") -> dict[str, object]:
    return field(
        "urls",
        label,
        "textarea",
        required=required,
        placeholder="https://www.jayagrocer.com/products/…\nhttps://www.fairprice.com.sg/product/…",
        description=f"One https:// address per line (up to {MAX_BULK_URLS}), from any shops. Each is read now; "
        "a shop that is not in the vendor list is added as a custom vendor.",
    )


def _url_lines(args: PanelArgs, *, required: bool = True) -> list[str]:
    urls: list[str] = []
    for index, line in enumerate(args.lines("urls", max_lines=MAX_BULK_URLS, max_len=2000), start=1):
        try:
            urls.append(PanelArgs({"url": line}).url("url"))
        except PanelError:
            raise PanelError(f"Line {index} is not an https:// address") from None
    if not urls and required:
        raise PanelError("Paste at least one product URL")
    return list(dict.fromkeys(urls))


def _manual_form(offer: Offer) -> list[dict[str, object]]:
    return [
        field(
            "price",
            "Price you pay now",
            "number",
            required=True,
            value=offer.price,
            minimum=0,
            step=0.01,
            description="For a shop the app cannot read (for example AEON): copy the price from its app or site",
        ),
        field("regular_price", "Price before promotion", "number", value=offer.regular_price, minimum=0, step=0.01),
        field("in_stock", "In stock", "checkbox", value=offer.in_stock is not False),
    ]


def _item_search(
    key: str = "item_id", label: str = "Tracking list item", item: Item | None = None, description: str = ""
) -> dict[str, object]:
    return field(
        key,
        label,
        "search",
        source="items",
        value=str(item.id) if item else "",
        value_label=item.name if item else "",
        description=description or "Optional: start typing to pick an item",
    )


def _inventory_form(row: InventoryRow | None, item: Item | None) -> list[dict[str, object]]:
    return [
        field("name", "Name", required=True, value=row.name if row else ""),
        _item_search(item=item),
        field("qty", "Quantity", "number", required=True, value=row.qty if row else 1, minimum=0, step=1),
        field("unit", "Unit", value=row.unit if row else "", placeholder="pcs, bottles, kg"),
        field(
            "location",
            "Location",
            "select",
            value=row.location if row else "Pantry",
            options=[(loc, loc) for loc in LOCATIONS],
            required=True,
        ),
        field("expiry", "Best before", "date", value=row.expiry if row else ""),
        field(
            "barcode",
            "Barcode or code",
            value=row.barcode if row else "",
            placeholder="scan or type; optional",
            description="Scan it into the inventory's search box later to find this row",
        ),
        field(
            "min_qty",
            "Keep at least",
            "number",
            value=row.min_qty if row else 0,
            minimum=0,
            step=1,
            description="Below this the linked item is added to the shopping list",
        ),
        _urls_field(required=False, label="Store pages for this product (optional)"),
    ]


def _vendor_form(vendor: Vendor) -> list[dict[str, object]]:
    fields = [field("name", "Name", required=True, value=vendor.name)]
    outlets = OUTLETS.get(vendor.key)
    if outlets:
        fields.append(
            field(
                "outlet",
                "Outlet",
                "select",
                value=vendor.outlet,
                options=[(url, f"{label} ({url.removeprefix('https://')})") for url, label in outlets],
                description="Each outlet has its own storefront and prices",
            )
        )
    else:
        fields.append(
            field(
                "outlet",
                "Storefront address",
                "url",
                value=vendor.outlet,
                description="Optional: another https:// address for this vendor's shop",
            )
        )
    fields.append(
        field(
            "postcode",
            "Postcode override",
            value=vendor.postcode,
            description="Empty: the postcode from the app's Configuration tab",
        )
    )
    if not vendor.preset:
        fields.append(
            field(
                "country",
                "Country",
                "select",
                required=True,
                value=vendor.country,
                options=COUNTRY_OPTIONS,
                description="Its prices are in this country's currency",
            )
        )
    fields.append(field("enabled", "Read this vendor", "checkbox", value=vendor.enabled))
    return fields


# -- view model ---------------------------------------------------------------------------------------------
# Every section follows one pattern (the home inventory's): a wide card with buttons in its header, an optional
# row of figures, one table with the row's own actions, and a notice line for what needs attention.
def state(app: App) -> dict[str, object]:
    db = app.db
    items = db.items()
    offers = db.offers()
    vendors = db.vendors()
    inventory = db.inventory()
    by_vendor = {v.id: v for v in vendors}
    by_item = {i.id: i for i in items}
    prices = compare.build(items, offers, vendors, inventory, parse_days=app.config.price_parse_days, now=app.clock())
    baskets = compare.baskets(prices)
    rates = app.rates if app.config.fx else None
    view = View(app, prices, rates, app.config.display_currency)
    sections = [
        {
            "page": "comparison",
            "title": "Price comparison",
            "icon": "mdi:format-list-checks",
            "cards": _matrix_cards(view, vendors, by_vendor),
        },
        {
            "page": "comparison",
            "title": "Cheapest to buy at each store",
            "icon": "mdi:basket",
            "cards": [_store_picks_card(view)],
        },
        {
            "page": "overview",
            "title": "Overview",
            "icon": "mdi:cart",
            "cards": _overview_cards(view, baskets, offers, vendors),
        },
        {"page": "overview", "title": "Cheapest to buy", "icon": "mdi:basket", "cards": _cheapest_cards(view, baskets)},
        {
            "page": "overview",
            "title": "Product URLs",
            "icon": "mdi:link-variant",
            "cards": [_offers_card(view, offers, by_vendor, by_item)],
        },
        {
            "page": "overview",
            "title": "Home inventory",
            "icon": "mdi:fridge",
            "cards": _inventory_cards(view, inventory, by_item),
        },
        {"page": "overview", "title": "Vendors & sources", "icon": "mdi:store", "cards": _vendor_cards(view, vendors)},
    ]
    to_buy = sum(1 for p in prices if p.need > 0)
    return {
        "title": TITLE,
        "subtitle": f"Version {app.version} · {len(items)} items tracked · {to_buy} to buy",
        "pages": [
            {"id": "comparison", "title": "Price comparison", "icon": "mdi:format-list-checks"},
            {"id": "overview", "title": "Overview & settings", "icon": "mdi:cart"},
        ],
        "sections": sections,
    }


class View:
    """What every card needs: the app, each item's prices, the exchange rate and the display currency."""

    def __init__(self, app: App, prices: Sequence[compare.ItemPrices], rates: Rates | None, display: str) -> None:
        self.app = app
        self.prices = prices
        self.by_item = {p.item.id: p for p in prices}
        self.rates = rates
        self.display = display

    def money(self, currency: str, value: float | None) -> dict[str, object]:
        """A price cell's text and its converted second line."""

        return {"text": _money(currency, value), "sub": _approx(self.rates, currency, value)}

    def anywhere(self, entry: compare.ItemPrices | None) -> dict[str, object]:
        """The cheapest price in either country, in the display currency."""

        best = entry.best_anywhere(self.rates, self.display) if entry else None
        if best is None:
            return cell("-", tone="off")
        row, value = best
        native = "" if row.currency == self.display else _money(row.currency, row.price)
        prefix = "" if row.currency == self.display else "≈ "
        return cell(f"{prefix}{_money(self.display, value)}", sub=_subs(row.store, native), strong=True)

    def rate_text(self) -> str:
        rates = self.rates
        if rates is None:
            return "off" if not self.app.config.fx else "not fetched yet"
        return f"1 S$ = RM {rates.sgd_myr:.4f}"


def _overview_cards(
    view: View,
    baskets: Sequence[compare.Basket],
    offers: Sequence[Offer],
    vendors: Sequence[Vendor],
) -> list[dict[str, object]]:
    app = view.app
    invalid = sum(1 for o in offers if o.valid is False)
    due = [o.next_check for o in offers if o.next_check and not o.manual]
    anywhere, counted = compare.anywhere_total(view.prices, view.rates, view.display)
    stats = [stat("To buy", sum(1 for p in view.prices if p.need > 0), "items")]
    stats.extend(
        stat(f"Cheapest basket {SYMBOL.get(b.currency, b.currency)}", f"{b.split_total:,.2f}", f"{b.items} items")
        for b in baskets
    )
    if view.rates is not None and counted:
        stats.append(stat("Cheapest anywhere", f"≈ {_money(view.display, anywhere)}", f"{counted} items"))
    stats += [
        stat("Exchange rate", view.rate_text(), _when(view.rates.day) if view.rates else ""),
        stat("Product URLs", len(offers), f"{invalid} invalid" if invalid else ""),
        stat("Next check", _when(min(due)) if due else "-"),
    ]
    blocked = [v.name for v in vendors if v.enabled and v.status in {"blocked", "changed", "down"}]
    card: dict[str, object] = {
        "id": "overview",
        "wide": True,
        "title": "Prices",
        "icon": "mdi:tag",
        "subtitle": f"Every product URL is parsed again every {app.config.price_parse_days} days",
        "badge": badge("Working", "warn") if app.busy else badge("Idle", "ok"),
        "stats": stats,
        "actions": [
            button("run.due", "Check due now", icon="mdi:refresh"),
            button("run.validity", "Run validity check", icon="mdi:check-decagram"),
            button(
                "run.fx",
                "Update exchange rate",
                icon="mdi:sync",
                disabled=not app.config.fx,
                reason="The exchange rate is switched off",
            ),
        ],
    }
    if app.busy:
        card["notice"] = notice(f"{app.busy}…", "neutral")
    elif app.last_job:
        card["notice"] = notice(*app.last_job)
    elif blocked:
        card["notice"] = notice(f"Not readable right now: {', '.join(blocked)} (see Vendors & sources)", "warn")
    elif view.rates is not None and view.rates.stale(app.clock().astimezone().date()):
        card["notice"] = notice(f"The exchange rate is from {_when(view.rates.day)}; conversions may be off", "warn")
    return [card]


def _search_button() -> dict[str, object]:
    return button(
        "search.run",
        "Search all vendors",
        icon="mdi:magnify",
        form=[field("q", "Search for", required=True, placeholder="fresh milk 1L")],
        submit="Search",
    )


def _search_card(view: View, by_vendor: dict[int, Vendor]) -> dict[str, object]:
    found = view.app.search_result
    rows: list[dict[str, object]] = []
    errors: list[str] = []
    if found is not None:
        for vendor_id, vendor_name, products, error in found.found:
            if error:
                errors.append(f"{vendor_name}: {error}")
            vendor = by_vendor.get(vendor_id)
            currency = vendor.currency if vendor else CURRENCY["MY"]  # the store's country, never the page's claim
            for product in products[:10]:
                price = view.money(currency, product.price)
                rows.append(
                    table_row(
                        f"{vendor_id}:{product.url}",
                        {
                            "vendor": vendor_name,
                            "product": cell(
                                product.title, url=product.url if product.url.startswith("https://") else ""
                            ),
                            "price": cell(
                                price["text"],
                                strong=True,
                                sub=_subs(
                                    f"was {_money(currency, product.regular_price)}" if product.regular_price else "",
                                    str(price["sub"]),
                                ),
                            ),
                            "stock": "-" if product.in_stock is None else "Yes" if product.in_stock else "No",
                        },
                        actions=[
                            button(
                                "search.link",
                                "Track",
                                {"vendor_id": str(vendor_id), "url": product.url, "title": product.title[:120]},
                                icon="mdi:plus",
                                form=[_item_search(description="Empty: a new item named after this product")],
                                form_title=f"Track {product.title[:60]}",
                                submit="Track",
                            ),
                        ],
                    )
                )
    card: dict[str, object] = {
        "id": "search",
        "wide": True,
        "title": f"Search results: {found.query}" if found else "Search",
        "icon": "mdi:magnify",
        "subtitle": "From the shops' own search, best matches first; 'Track' adds a result to the price comparison",
        "table": table(
            [
                column("vendor", "Vendor"),
                column("product", "Product"),
                column("price", "Price", align="right"),
                column("stock", "In stock"),
            ],
            rows,
            empty="Nothing found",
        ),
        "actions": [_search_button(), button("search.clear", "Clear", icon="mdi:close")],
    }
    if errors:
        card["notice"] = notice(" · ".join(errors)[:400], "warn")
    return card


def _cheapest_cards(view: View, baskets: Sequence[compare.Basket]) -> list[dict[str, object]]:
    wanted = [p for p in view.prices if p.need > 0]
    rows = []
    for entry in wanted:
        for currency in entry.currencies or ["-"]:
            best = entry.best(currency) if currency != "-" else None
            best_unit = entry.best_unit(currency) if currency != "-" else None
            price = view.money(currency, best.price if best else None)
            rows.append(
                table_row(
                    f"{entry.item.id}:{currency}",
                    {
                        "item": cell(entry.item.name, sub=entry.item.size),
                        "need": _qty(entry.need),
                        "store": cell(
                            best.store if best else "No price yet",
                            tone="" if best else "off",
                            url=best.url if best and best.url.startswith("https://") else "",
                        ),
                        "price": cell(
                            price["text"] if best else "-",
                            strong=True,
                            sub=_subs(
                                f"was {_money(currency, best.regular_price)}" if best and best.regular_price else "",
                                str(price["sub"]) if best else "",
                            ),
                        ),
                        "unit": cell(
                            _unit(best_unit.unit_price, best_unit.unit_label, currency) if best_unit else "-",
                            sub=best_unit.store if best_unit and best and best_unit.store != best.store else "",
                        ),
                        "anywhere": view.anywhere(entry),
                    },
                )
            )
    display = SYMBOL.get(view.display, view.display)
    items_card: dict[str, object] = {
        "id": "cheapest-items",
        "wide": True,
        "title": "Cheapest per item",
        "icon": "mdi:tag",
        "subtitle": "Items to buy (set 'To buy' on an item, or a minimum in the home inventory)",
        "table": table(
            [
                column("item", "Item"),
                column("need", "Qty", align="right"),
                column("store", "Cheapest at"),
                column("price", "Price", align="right"),
                column("unit", "Best unit price"),
                column("anywhere", f"Cheapest anywhere ({display})", align="right"),
            ],
            rows,
            empty="Nothing to buy. Set 'To buy' on a tracking-list item.",
        ),
    }
    if view.rates is None:
        items_card["notice"] = notice(
            "No exchange rate yet: prices are only compared within RM and within S$", "neutral"
        )
    store_rows = []
    split_rows = []
    stats = []
    for basket in baskets:
        symbol = SYMBOL.get(basket.currency, basket.currency)
        best_single = basket.single[0] if basket.single else None
        stats.append(stat(f"Cheapest split {symbol}", f"{basket.split_total:,.2f}", f"{basket.items} items"))
        if best_single:
            stats.append(stat(f"One store {symbol}", f"{best_single.total:,.2f}", best_single.store))
        for index, store in enumerate(basket.single[:SHOWN_BASKET_STORES]):
            total = view.money(basket.currency, store.total)
            store_rows.append(
                table_row(
                    f"{basket.currency}:{store.store_key}",
                    {
                        "store": cell(store.store, sub=basket.currency),
                        "covered": f"{store.covered} of {basket.items}",
                        "total": cell(total["text"], sub=str(total["sub"]), strong=index == 0),
                        "missing": ", ".join(store.missing[:4]) + ("…" if len(store.missing) > 4 else ""),  # noqa: PLR2004
                    },
                    tone="ok" if index == 0 and not store.missing else "",
                )
            )
        for store_name, lines in sorted(basket.split.items()):
            for name, qty, line, url in lines:
                total = view.money(basket.currency, line)
                split_rows.append(
                    table_row(
                        f"{basket.currency}:{store_name}:{name}",
                        {
                            "store": cell(store_name, sub=basket.currency),
                            "item": cell(name, url=url if url.startswith("https://") else ""),
                            "qty": _qty(qty),
                            "total": cell(total["text"], sub=str(total["sub"])),
                        },
                    )
                )
    baskets_card: dict[str, object] = {
        "id": "baskets",
        "wide": True,
        "title": "Stores compared",
        "icon": "mdi:store",
        "subtitle": "Each store's total for the items it has (best first, per currency)",
        "stats": stats,
        "table": table(
            [
                column("store", "Store"),
                column("covered", "Has"),
                column("total", "Total", align="right"),
                column("missing", "Missing"),
            ],
            store_rows,
            empty="No prices for the items to buy yet.",
        ),
    }
    split_card: dict[str, object] = {
        "id": "split",
        "wide": True,
        "title": "Shopping list: each item where it is cheapest",
        "icon": "mdi:basket",
        "subtitle": "Grouped by store, within each currency",
        "table": table(
            [
                column("store", "Buy at"),
                column("item", "Item"),
                column("qty", "Qty", align="right"),
                column("total", "Total", align="right"),
            ],
            split_rows,
            empty="Nothing to buy yet.",
        ),
    }
    return [items_card, baskets_card, split_card]


def _matrix_cell(  # noqa: PLR0913, PLR0917 - one cell's parts
    view: View,
    row: compare.PriceRow | None,
    value: float | None,
    low: float | None,
    high: float | None,
    problem: str = "",
) -> dict[str, object]:
    """One store's cell: its price, size and unit price, tinted when cheapest or dearest."""

    if row is None:
        return cell(PROBLEMS.get(problem, "N/A"), tone="off")
    if not row.usable:
        return cell(_money(row.currency, row.price), sub=row.note or "not current", tone="off")
    fill = ""
    if value is not None and low is not None and high is not None and high > low:
        fill = "good" if value <= low else "bad" if value >= high else ""
    return cell(
        _money(row.currency, row.price),
        sub=_subs(
            _approx(view.rates, row.currency, row.price),
            row.size,
            _unit(row.unit_price, row.unit_label, row.currency) if row.unit_price is not None else "",
        ),
        fill=fill,
        flag="promo" if row.regular_price else "",
        url=row.url if row.url.startswith("https://") else "",
    )


def _cheapest_cell(view: View, entry: compare.ItemPrices) -> dict[str, object]:
    """The best buy of one item, saying what it was ranked by."""

    row = entry.best_value(view.rates, view.display)
    if row is None:
        return cell("No price yet", tone="off")
    approx = row.currency != view.display
    value = view.rates.convert(row.price, row.currency, view.display) if approx and view.rates else row.price
    if entry.by_unit and row.unit_price is not None:
        basis = _unit(row.unit_price, row.unit_label, row.currency)
    else:
        basis = "sizes differ" if entry.sizes_differ else ""
    return cell(
        f"{'≈ ' if approx else ''}{_money(view.display, value)}",
        chip=row.group or row.store,
        sub=_subs(_money(row.currency, row.price) if approx else "", basis),
        fill="best",
        strong=True,
    )


def _matrix_cards(view: View, vendors: Sequence[Vendor], by_vendor: dict[int, Vendor]) -> list[dict[str, object]]:
    """The price comparison: one row per item, the cheapest first, then every store side by side."""

    columns_all = compare.matrix_columns(vendors)
    priced = {r.group for entry in view.prices for r in entry.rows}
    groups = [g for g in columns_all if g.group in priced] or columns_all  # a store without any price is left out
    display = view.display
    rows = []
    latest = ""
    for entry in view.prices[:MAX_ROWS]:
        item = entry.item
        shown = {g.group: compare.cheapest_in(entry, g.group) for g in groups}
        values: dict[str, float] = {}
        for group, row in shown.items():
            if row is None or not row.usable:
                continue
            latest = max(latest, row.checked)
            value = entry.comparable(row, view.rates, display)
            if value is not None:
                values[group] = value
        low = min(values.values()) if values else None
        high = max(values.values()) if values else None
        cheapest = _cheapest_cell(view, entry)
        cells: dict[str, object] = {
            "item": cell(
                item.name,
                sub=_subs(
                    item.size or item.brand,
                    f"to buy {_qty(entry.need)}" if entry.need else "",
                    "barcodes differ" if len(entry.barcodes) > 1 else "",
                ),
                strong=True,
            ),
            "cheapest": cheapest,
        }
        for index, store in enumerate(groups):
            row = shown[store.group]
            cells[f"s{index}"] = _matrix_cell(
                view, row, values.get(store.group), low, high, entry.problems.get(store.group, "")
            )
        stores = sorted({r.group or r.store for r in entry.rows})
        rows.append(
            table_row(
                str(item.id),
                cells,
                search=" ".join(
                    x for x in (item.name, item.brand, item.size, item.category, *stores, *entry.barcodes) if x
                ),
                actions=[
                    button("item.show", "Prices", {"id": str(item.id)}, icon="mdi:chart-bar"),
                    _add_urls_button(item),
                    button(
                        "item.buy",
                        "To buy",
                        {"id": str(item.id)},
                        icon="mdi:cart-outline",
                        form=[field("qty", "Quantity to buy", "number", value=item.to_buy_qty, minimum=0, step=1)],
                        form_title=f"Buy {item.name}",
                    ),
                    button(
                        "item.edit",
                        "Edit",
                        {"id": str(item.id)},
                        icon="mdi:pencil",
                        form=_item_form(item),
                        form_title=f"Edit {item.name}",
                    ),
                    button(
                        "item.delete",
                        "Delete",
                        {"id": str(item.id)},
                        icon="mdi:delete",
                        danger=True,
                        confirm=f"Delete {item.name}? Its product URLs are kept, unlinked.",
                    ),
                ],
            )
        )
    columns = [
        column("item", "Item", sticky=True),
        column("cheapest", "Cheapest!", align="center", sticky=True, fill="best"),
        *(column(f"s{index}", g.group, align="right", group=g.group) for index, g in enumerate(groups)),
    ]
    note = f"Last updated: {_when(latest)}" if latest else ""
    note = _subs(
        note,
        f"green = cheapest, red = dearest in each row (by unit price where every pack size is known; compared in {SYMBOL.get(display, display)}"
        + (" with the day's exchange rate)" if view.rates else "; no exchange rate yet)"),
    )
    cards: list[dict[str, object]] = [
        {
            "id": "items",
            "wide": True,
            "title": "Price comparison",
            "icon": "mdi:format-list-checks",
            "subtitle": "Like a spreadsheet: click a heading to sort, pick one store, or search; Enter searches the shops",
            "stats": [
                stat("Items", len(view.prices)),
                stat("To buy", sum(1 for p in view.prices if p.need > 0)),
                stat("Stores", len(groups)),
                stat("Without a price", sum(1 for p in view.prices if not any(r.usable for r in p.rows))),
            ],
            "table": table(
                columns,
                rows,
                empty="Add the groceries you buy, then paste their store URLs or search the vendors.",
                note=note,
                search="Search items or stores; Enter searches the shops",
                search_action="search.run",
                sortable=True,
                column_filter="Store",
            ),
            "actions": [
                button(
                    "item.add", "Add item", icon="mdi:plus", form=_item_form(), form_title="Add to the tracking list"
                ),
                _search_button(),
            ],
        }
    ]
    if view.app.search_result is not None:
        cards.append(_search_card(view, by_vendor))
    if view.app.selected_item is not None and view.app.selected_from == "items":
        selected = view.by_item.get(view.app.selected_item)
        if selected is not None:
            cards.append(_item_detail_card(view, selected))
    return cards


def _next_best(pick: compare.StorePick) -> dict[str, object]:
    """The next-best store's price for a pick, and how much the pick saves."""

    beat = pick.next_best
    if beat is None:
        return cell("Only store", tone="off")
    saving = beat.price - pick.row.price
    return cell(
        _money(pick.currency, beat.price),
        sub=_subs(beat.group, f"saves {_money(pick.currency, saving)}" if saving > 0 else "same price"),
    )


def _store_picks_card(view: View) -> dict[str, object]:
    """What to buy at each store: the items it sells cheaper than any other store (switch stores with the dropdown)."""

    picks = compare.cheapest_by_store(view.prices)
    rows = []
    for pick in picks:
        entry, row = pick.entry, pick.row
        need = entry.need
        total = view.money(pick.currency, round(row.price * need, 2)) if need > 0 else None
        price = view.money(pick.currency, row.price)
        rows.append(
            table_row(
                f"{pick.group}:{pick.currency}:{entry.item.id}",
                {
                    "store": cell(pick.group, sub=pick.currency),
                    "item": cell(entry.item.name, sub=entry.item.size or entry.item.brand, strong=True),
                    "price": cell(
                        price["text"],
                        sub=_subs(
                            f"was {_money(pick.currency, row.regular_price)}" if row.regular_price else "",
                            str(price["sub"]),
                        ),
                        strong=True,
                        fill="good",
                        url=row.url if row.url.startswith("https://") else "",
                    ),
                    "unit": _unit(row.unit_price, row.unit_label, pick.currency) if row.unit_price else "-",
                    "need": _qty(need) if need > 0 else "-",
                    "total": cell(total["text"], sub=str(total["sub"])) if total else "-",
                    "next": _next_best(pick),
                },
                search=f"{pick.group} {entry.item.name} {entry.item.brand} {entry.item.size} {entry.item.category}",
                group=pick.group,
            )
        )
    stores = {p.group for p in picks}
    return {
        "id": "store-picks",
        "wide": True,
        "title": "Cheapest to purchase at each store",
        "icon": "mdi:basket",
        "subtitle": "Items where the store has the lowest price (RM with RM, S$ with S$); the dropdown switches stores",
        "stats": [stat("Stores with a cheapest item", len(stores)), stat("Cheapest picks", len(picks))],
        "table": table(
            [
                column("store", "Store", sticky=True),
                column("item", "Item", sticky=True),
                column("price", "Price", align="right"),
                column("unit", "Unit price", align="right"),
                column("need", "To buy", align="right"),
                column("total", "Total", align="right"),
                column("next", "Next best", align="right"),
            ],
            rows,
            empty="No cheapest picks yet: they appear once an item has a current price at a store.",
            search="Search stores or items",
            sortable=True,
            row_filter="Store",
        ),
    }


def _add_urls_button(
    item: Item | None, args: dict[str, str] | None = None, label: str = "Add store URLs"
) -> dict[str, object]:
    return button(
        "offer.bulk",
        label,
        args or {"item_id": str(item.id) if item else ""},
        icon="mdi:link-variant",
        form=[_urls_field()],
        form_title=f"Store pages for {item.name}" if item else "Store pages for this product",
        submit="Add and read",
    )


def _item_detail_card(view: View, entry: compare.ItemPrices) -> dict[str, object]:
    app = view.app
    item = entry.item
    rows = []
    best = {c: entry.best(c) for c in entry.currencies}
    overall = entry.best_anywhere(view.rates, view.display)
    for row in entry.rows:
        is_best = best.get(row.currency) is row
        is_overall = overall is not None and overall[0] is row
        rows.append(
            table_row(
                f"{row.store_key}:{row.offer_id}",
                {
                    "store": cell(
                        row.store,
                        sub="cheapest anywhere" if is_overall else "",
                        url=row.url if row.url.startswith("https://") else "",
                    ),
                    "price": cell(
                        _money(row.currency, row.price),
                        strong=is_best,
                        tone="ok" if is_best else "",
                        sub=_subs(
                            f"was {_money(row.currency, row.regular_price)}" if row.regular_price else "",
                            _approx(view.rates, row.currency, row.price),
                        ),
                    ),
                    "unit": _unit(row.unit_price, row.unit_label, row.currency) or "-",
                    "barcode": row.barcode or "-",
                    "stock": "-" if row.in_stock is None else "Yes" if row.in_stock else "No",
                    "checked": cell(_when(row.checked), sub=row.note, tone="" if row.usable else "off"),
                },
                tone="" if row.usable else "off",
            )
        )
    offer_ids = [r.offer_id for r in entry.rows if r.offer_id is not None]
    since = (app.clock() - dt.timedelta(days=30)).date().isoformat()
    history = app.db.history(offer_ids, since)
    daily: dict[str, float] = {}
    for points in history.values():
        for day, price in points:
            daily[day] = min(daily.get(day, price), price)
    return {
        "id": f"item-{item.id}",
        "wide": True,
        "title": f"Prices: {item.name}",
        "icon": "mdi:chart-bar",
        "subtitle": "Every store's price, cheapest first per currency (greyed out: not used for the cheapest view)"
        + (". Barcodes differ: check the pack size and variant" if len(entry.barcodes) > 1 else ""),
        "stats": [
            stat("Cheapest anywhere", view.anywhere(entry)["text"]),
            stat("Target", item.target_price),
        ],
        "table": table(
            [
                column("store", "Store"),
                column("price", "Price", align="right"),
                column("unit", "Unit price"),
                column("barcode", "Barcode"),
                column("stock", "In stock"),
                column("checked", "Checked"),
            ],
            rows,
            empty="No prices yet: add store URLs or track a search result.",
        ),
        "chart": chart(
            "Cheapest price, last 30 days",
            sorted(daily.items()),
            "",
            f"{len(daily)} day{'s' if len(daily) != 1 else ''} with a price",
        ),
        "actions": [
            _add_urls_button(item),
            button("item.hide", "Close", icon="mdi:close"),
        ],
    }


def _offers_card(
    view: View, offers: Sequence[Offer], by_vendor: dict[int, Vendor], by_item: dict[int, Item]
) -> dict[str, object]:
    rows = []
    for offer in offers[:MAX_ROWS]:
        vendor = by_vendor.get(offer.vendor_id)
        item = by_item.get(offer.item_id) if offer.item_id is not None else None
        currency = vendor.currency if vendor else offer.currency
        rows.append(
            table_row(
                str(offer.id),
                {
                    "product": cell(
                        offer.title or offer.url,
                        url=offer.url,
                        sub=_subs(vendor.name if vendor else "?", item.name if item else "not linked", offer.barcode),
                    ),
                    "price": cell(
                        _money(currency, offer.price),
                        strong=True,
                        sub=_subs(
                            f"was {_money(currency, offer.regular_price)}" if offer.regular_price else "",
                            _approx(view.rates, currency, offer.price),
                        ),
                    ),
                    "valid": cell(
                        "✎" if offer.manual else "✓" if offer.valid else "✗" if offer.valid is False else "?",
                        tone="ok" if offer.valid else "error" if offer.valid is False else "off",
                        sub="entered by hand" if offer.manual else STATUS_TEXT.get(offer.status, (offer.status, ""))[0],
                    ),
                    "checked": cell(_when(offer.last_checked), sub=offer.status_reason[:120]),
                    "changed": _when(offer.last_changed),
                    "next": "-" if offer.manual else _when(offer.next_check),
                },
                actions=[
                    button("offer.check", "Check now", {"id": str(offer.id)}, icon="mdi:refresh"),
                    button(
                        "offer.manual",
                        "Enter price",
                        {"id": str(offer.id)},
                        icon="mdi:tag",
                        form=_manual_form(offer),
                        form_title=f"Price at {vendor.name if vendor else 'this shop'}",
                        submit="Save price",
                    ),
                    button(
                        "offer.edit",
                        "Edit",
                        {"id": str(offer.id)},
                        icon="mdi:pencil",
                        form=[
                            field("url", "Product page address", "url", required=True, value=offer.url),
                            _item_search(item=item),
                            field(
                                "barcode",
                                "Barcode (UPC / EAN)",
                                value=offer.barcode,
                                placeholder="scan or type; optional",
                                description="Empty: taken from the page, where the shop publishes one",
                            ),
                        ],
                        form_title="Edit product URL",
                    ),
                    button(
                        "offer.delete",
                        "Delete",
                        {"id": str(offer.id)},
                        icon="mdi:delete",
                        danger=True,
                        confirm="Stop tracking this product URL? Its price history is deleted too.",
                    ),
                ],
                tone="" if offer.valid is not False else "off",
            )
        )
    invalid = sum(1 for o in offers if o.valid is False)
    card: dict[str, object] = {
        "id": "offers",
        "wide": True,
        "title": "Product URLs",
        "icon": "mdi:link-variant",
        "subtitle": "One row per store page; valid = the last check read a price",
        "stats": [
            stat("Product URLs", len(offers)),
            stat("Invalid", invalid),
            stat("Entered by hand", sum(1 for o in offers if o.manual)),
            stat("Not linked", sum(1 for o in offers if o.item_id is None)),
        ],
        "table": table(
            [
                column("product", "Product"),
                column("price", "Price", align="right"),
                column("valid", "Valid"),
                column("checked", "Last check"),
                column("changed", "Price changed"),
                column("next", "Next check"),
            ],
            rows,
            empty="No product URLs yet: paste store pages for an item or an inventory row.",
        ),
        "actions": [
            button(
                "offer.bulk",
                "Add product URLs",
                icon="mdi:plus",
                form=[_urls_field(), _item_search(description="The product these links are for, e.g. one hand soap")],
                form_title="Store pages for one product",
                submit="Add and read",
            ),
        ],
    }
    if invalid:
        card["notice"] = notice(
            f"{invalid} product URL{'s' if invalid != 1 else ''} could not be read on the last check; "
            "'Enter price' keeps a shop the app cannot read in the comparison",
            "warn",
        )
    return card


def _inventory_cards(  # noqa: PLR0915 - one card, many cells
    view: View, rows: Sequence[InventoryRow], by_item: dict[int, Item]
) -> list[dict[str, object]]:
    today = view.app.clock().astimezone().date()
    table_rows = []
    low = expiring = 0
    stock_value = 0.0
    valued = 0
    approx = False
    for row in rows[:MAX_ROWS]:
        item = by_item.get(row.item_id) if row.item_id is not None else None
        entry = view.by_item.get(row.item_id) if row.item_id is not None else None
        expiry_tone = ""
        expiry_sub = ""
        if row.expiry:
            try:
                days = (dt.date.fromisoformat(row.expiry) - today).days
            except ValueError:
                days = None
            if days is not None and days < 0:
                expiry_tone, expiry_sub = "error", "expired"
                expiring += 1
            elif days is not None and days <= EXPIRY_SOON_DAYS:
                expiry_tone, expiry_sub = "warn", f"in {days} day{'s' if days != 1 else ''}"
                expiring += 1
        low += int(row.low)
        actions = [
            button(
                "inv.stock",
                "Bought",
                {"id": str(row.id)},
                icon="mdi:plus",
                form=[
                    field("qty", "Quantity bought", "number", required=True, value=1, minimum=0, step=1),
                    field(
                        "expiry",
                        "Best before (optional)",
                        "date",
                        description="Kept if the stock already expires sooner",
                    ),
                ],
                form_title=f"Bought {row.name}",
            ),
            button(
                "inv.use",
                "Use",
                {"id": str(row.id)},
                icon="mdi:minus",
                disabled=row.qty <= 0,
                reason="None left",
                form=[field("qty", "Quantity used", "number", required=True, value=1, minimum=0, step=1)],
                form_title=f"Use {row.name}",
            ),
            button(
                "inv.urls",
                "Add store URLs",
                {"id": str(row.id)},
                icon="mdi:link-variant",
                form=[_urls_field()],
                form_title=f"Store pages for {row.name}",
                submit="Add and read",
            ),
        ]
        if item is not None:
            actions.append(button("inv.prices", "Prices", {"id": str(row.id)}, icon="mdi:chart-bar"))
        actions += [
            button(
                "inv.edit",
                "Edit",
                {"id": str(row.id)},
                icon="mdi:pencil",
                form=_inventory_form(row, item),
                form_title=f"Edit {row.name}",
            ),
            button(
                "inv.delete",
                "Delete",
                {"id": str(row.id)},
                icon="mdi:delete",
                danger=True,
                confirm=f"Remove {row.name} from the inventory?",
            ),
        ]
        cheapest = view.anywhere(entry) if entry and any(r.usable for r in entry.rows) else cell("-", tone="off")
        best = entry.best_anywhere(view.rates, view.display) if entry else None
        worth = cell("-", tone="off")
        if best is not None and row.qty > 0:
            line = round(best[1] * row.qty, 2)
            stock_value += line
            valued += 1
            approx = approx or best[0].currency != view.display
            worth = cell(_money(view.display, line))
        short = max(row.min_qty - row.qty, 0.0) if row.min_qty else 0.0
        table_rows.append(
            table_row(
                str(row.id),
                {
                    "name": cell(row.name, sub=f"→ {item.name}" if item and item.name != row.name else ""),
                    "qty": cell(
                        f"{_qty(row.qty)} {row.unit}".strip(),
                        tone="warn" if row.low else "",
                        sub=f"keep {_qty(row.min_qty)}" if row.min_qty else "",
                    ),
                    "location": row.location,
                    "expiry": cell(_when(row.expiry), tone=expiry_tone, sub=expiry_sub),
                    "short": cell(_qty(short), tone="warn", strong=True) if short else cell("-", tone="off"),
                    "worth": worth,
                    "cheapest": cheapest,
                    "links": f"{sum(1 for r in entry.rows if r.usable)} / {len(entry.rows)}" if entry else "-",
                },
                actions=actions,
                search=" ".join(
                    x
                    for x in (
                        row.name,
                        item.name if item else "",
                        row.barcode,
                        *(entry.barcodes if entry else ()),
                        row.location,
                        row.unit,
                    )
                    if x
                ),
                group=row.location,
            )
        )
    display = SYMBOL.get(view.display, view.display)
    card: dict[str, object] = {
        "id": "inventory",
        "wide": True,
        "title": "Home inventory",
        "icon": "mdi:fridge",
        "subtitle": "What is at home: sort, filter by place, or scan a barcode into the search box",
        "stats": [
            stat("Rows", len(rows)),
            stat("Running low", low),
            stat("Expiring soon", expiring),
            stat("Stock value", f"{'≈ ' if approx else ''}{_money(view.display, stock_value)}", f"{valued} priced")
            if valued
            else stat("Stock value", "-"),
            stat(
                "With store prices", sum(1 for r in rows if r.item_id in view.by_item and view.by_item[r.item_id].rows)
            ),
        ],
        "table": table(
            [
                column("name", "Item"),
                column("qty", "Qty", align="right"),
                column("location", "Where"),
                column("expiry", "Best before"),
                column("short", "To buy", align="right"),
                column("worth", f"Worth ({display})", align="right"),
                column("cheapest", f"Cheapest now ({display})", align="right"),
                column("links", "Prices", align="right"),
            ],
            table_rows,
            empty="Nothing in the inventory yet.",
            search="Search the inventory or scan a barcode",
            sortable=True,
            row_filter="Place",
        ),
        "actions": [
            button(
                "inv.add",
                "Add",
                icon="mdi:plus",
                form=_inventory_form(None, None),
                form_title="Add to the home inventory",
            )
        ],
    }
    if low or expiring:
        parts = []
        if low:
            parts.append(f"{low} running low (added to 'To buy')")
        if expiring:
            parts.append(f"{expiring} expired or expiring soon")
        card["notice"] = notice(" · ".join(parts), "warn")
    cards: list[dict[str, object]] = [card, _stock_journal_card(view.app)]
    if view.app.selected_item is not None and view.app.selected_from == "inventory":
        selected = view.by_item.get(view.app.selected_item)
        if selected is not None:
            cards.append(_item_detail_card(view, selected))
    return cards


def _stock_journal_card(app: App) -> dict[str, object]:
    """What was bought, used or corrected lately (like Grocy's stock journal)."""

    rows = [
        table_row(
            str(change.id),
            {
                "when": _when(change.at),
                "name": cell(change.name, strong=True),
                "change": cell(
                    f"{'+' if change.delta > 0 else '-'}{_qty(abs(change.delta))}",
                    tone="ok" if change.delta > 0 else "warn",
                ),
                "after": _qty(change.qty_after),
                "reason": change.reason,
            },
        )
        for change in app.db.stock_log()
    ]
    return {
        "id": "stock-journal",
        "wide": True,
        "title": "Stock journal",
        "icon": "mdi:format-list-checks",
        "subtitle": "The latest changes to the inventory",
        "table": table(
            [
                column("when", "When"),
                column("name", "Item"),
                column("change", "Change", align="right"),
                column("after", "Left", align="right"),
                column("reason", "What happened"),
            ],
            rows,
            empty="No stock changes yet.",
            search="Search the journal",
        ),
    }


def _vendor_cards(view: View, vendors: Sequence[Vendor]) -> list[dict[str, object]]:
    app = view.app
    config = app.config
    rows = []
    missing_postcode = []
    for vendor in vendors:
        postcode = vendor.postcode or config.postcode(vendor.country)
        if vendor.key in OUTLETS and not vendor.outlet:
            outlet = "Default store"
        else:
            outlet = (vendor.outlet or vendor.base_url).removeprefix("https://")
        if vendor.enabled and vendor.key in {"fairprice", "village-grocer", "jaya-grocer"} and not postcode:
            missing_postcode.append(vendor.name)
        rows.append(
            table_row(
                str(vendor.id),
                {
                    "vendor": cell(
                        vendor.name,
                        sub=f"{vendor.country} · {SYMBOL.get(vendor.currency, vendor.currency)} · {vendor.adapter}"
                        + (" · search" if vendor.can_search else " · by URL")
                        + ("" if vendor.preset else " · custom"),
                    ),
                    "outlet": cell(
                        outlet,
                        sub=f"postcode {postcode}" + (" (override)" if vendor.postcode else "")
                        if postcode
                        else "no postcode",
                    ),
                    "status": _status(
                        vendor.status if vendor.enabled else "unchecked",
                        vendor.status_reason if vendor.enabled else "switched off",
                    ),
                    "checked": _when(vendor.last_checked),
                },
                actions=[
                    button(
                        "vendor.probe",
                        "Check now",
                        {"id": str(vendor.id)},
                        icon="mdi:check-decagram",
                        disabled=not vendor.enabled,
                        reason="Switched off",
                    ),
                    button(
                        "vendor.edit",
                        "Edit",
                        {"id": str(vendor.id)},
                        icon="mdi:pencil",
                        form=_vendor_form(vendor),
                        form_title=f"Edit {vendor.name}",
                    ),
                    *(
                        []
                        if vendor.preset
                        else [
                            button(
                                "vendor.delete",
                                "Delete",
                                {"id": str(vendor.id)},
                                icon="mdi:delete",
                                danger=True,
                                confirm=f"Delete {vendor.name} and all its product URLs?",
                            )
                        ]
                    ),
                ],
                tone="" if vendor.enabled else "off",
            )
        )
    enabled = [v for v in vendors if v.enabled]
    vendors_card: dict[str, object] = {
        "id": "vendors",
        "wide": True,
        "title": "Vendors",
        "icon": "mdi:store",
        "subtitle": "Read through their own APIs or page data; robots.txt and rate limits are respected. "
        "Prices are in the currency of the store's country.",
        "stats": [
            stat("Vendors", len(vendors)),
            stat("Switched on", len(enabled)),
            stat("Readable", sum(1 for v in enabled if v.status == "ok")),
            stat("Custom", sum(1 for v in vendors if not v.preset)),
        ],
        "table": table(
            [
                column("vendor", "Vendor"),
                column("outlet", "Outlet"),
                column("status", "Status"),
                column("checked", "Checked"),
            ],
            rows,
        ),
        "actions": [
            button(
                "vendor.add",
                "Add a vendor",
                icon="mdi:plus",
                form=[
                    field("name", "Name", required=True),
                    field("url", "Shop address", "url", required=True, placeholder="https://shop.example.com"),
                    field("country", "Country", "select", required=True, value="MY", options=COUNTRY_OPTIONS),
                    field(
                        "adapter",
                        "How to read it",
                        "select",
                        required=True,
                        value="productpage",
                        options=[("productpage", "Product pages (structured data)"), ("shopify", "Shopify store")],
                    ),
                ],
                form_title="Add a vendor",
            ),
            button("run.validity", "Check every vendor", icon="mdi:check-decagram"),
        ],
    }
    if missing_postcode:
        vendors_card["notice"] = notice(
            f"Set postcode_my / postcode_sg in the Configuration tab for {', '.join(missing_postcode)}", "warn"
        )
    return [vendors_card, _fx_card(view), _settings_card(view), _phones_card(app)]


def _fx_card(view: View) -> dict[str, object]:
    app = view.app
    rates = view.rates
    since = (app.clock() - dt.timedelta(days=KEEP_DAYS)).date().isoformat()
    history = app.db.rates(since)
    rows = [
        table_row(day, {"day": _when(day), "sgd": f"RM {rate:.4f}", "myr": f"S$ {1 / rate:.4f}"})
        for day, rate in reversed(history[-7:])
    ]
    last = app.db.last_run("fx")
    card: dict[str, object] = {
        "id": "fx",
        "wide": True,
        "title": "Exchange rate",
        "icon": "mdi:cash-clock",
        "subtitle": "SGD/MYR once a day: ExchangeRate-API's market rate, then the ECB, then Bank Negara Malaysia. "
        "Converted prices are marked ≈",
        "stats": [
            stat("1 S$", f"RM {rates.sgd_myr:.4f}" if rates else "-"),
            stat("RM 1", f"S$ {1 / rates.sgd_myr:.4f}" if rates else "-"),
            stat("Rate of", _when(rates.day) if rates else "-", rates.source if rates else ""),
            stat("Compare in", view.display),
        ],
        "table": table(
            [column("day", "Day"), column("sgd", "1 S$", align="right"), column("myr", "RM 1", align="right")],
            rows,
            title="Last 7 rates",
            empty="No rate yet.",
        ),
        "chart": chart(f"1 S$ in RM, last {KEEP_DAYS} days", history, "RM", f"{len(history)} days"),
        "actions": [
            button(
                "run.fx",
                "Update now",
                icon="mdi:sync",
                disabled=not app.config.fx,
                reason="The exchange rate is switched off",
            )
        ],
    }
    if not app.config.fx:
        card["notice"] = notice("The exchange rate is switched off in the settings below", "neutral")
    elif last is not None and not last.ok:
        card["notice"] = notice(last.message[:300], "warn")
    return card


def _settings_card(view: View) -> dict[str, object]:
    config = view.app.config
    return {
        "id": "settings",
        "wide": True,
        "title": "Settings",
        "icon": "mdi:cog",
        "subtitle": "Postcodes, the parse interval, the comparison currency and the database location are in the "
        "Configuration tab",
        "stats": [
            stat("Postcode MY", config.postcode_my or "not set"),
            stat("Postcode SG", config.postcode_sg or "not set"),
            stat("Parse every", config.price_parse_days, "days"),
            stat("Compare in", config.display_currency),
            stat("Database", str(config.db_path)),
        ],
        "toggles": [
            switch(
                "opt:fx",
                "Daily exchange rate",
                config.fx,
                f"Daily after {config.fx_hour}:00",
                icon="mdi:cash-clock",
            ),
            switch(
                "opt:notify_on_price_drop",
                "Price-drop notifications",
                config.notify_on_price_drop,
                "When a price reaches an item's target",
                icon="mdi:bell",
            ),
            switch(
                "opt:notify_on_failure",
                "Failure notifications",
                config.notify_on_failure,
                "When an import fails",
                icon="mdi:alert",
            ),
        ],
    }


def _phones_card(app: App) -> dict[str, object]:
    return {
        "id": "phones",
        "wide": True,
        "title": "Phones",
        "icon": "mdi:cellphone",
        "subtitle": "Companion apps linked to this Home Assistant (found automatically)",
        "toggles": [
            switch(
                f"phone:{name}",
                name.removeprefix("mobile_app_").replace("_", " "),
                app.phones.get(name, True) is not False,
                name,
                icon="mdi:cellphone",
            )
            for name in sorted(app.discovered)
        ],
        "empty": "No mobile apps found. Without phones a persistent notification is used.",
    }


# -- toggles ---------------------------------------------------------------------------------------------------
OPTION_TOGGLES = {
    "opt:fx": "fx",
    "opt:notify_on_price_drop": "notify_on_price_drop",
    "opt:notify_on_failure": "notify_on_failure",
}


def toggle(app: App, toggle_id: str, value: bool) -> None:
    if toggle_id in OPTION_TOGGLES:
        name = OPTION_TOGGLES[toggle_id]
        app.update_options(lambda raw: raw.__setitem__(name, value))
        return
    if toggle_id.startswith("vendor:") and ITEM_ID.fullmatch(toggle_id.removeprefix("vendor:")):
        app.db.set_vendor_enabled(int(toggle_id.removeprefix("vendor:")), value)
        return
    if toggle_id.startswith("phone:"):
        app.set_phone(toggle_id.removeprefix("phone:"), value)
        return
    raise PanelError("Unknown switch; reload the page")


# -- actions ------------------------------------------------------------------------------------------------------
def _item_fields(args: PanelArgs) -> dict[str, object]:
    return {
        "name": args.text("name", max_len=120, required=True),
        "brand": args.text("brand", max_len=80),
        "size": args.text("size", max_len=40),
        "category": args.text("category", max_len=60),
        "target_price": args.number("target_price", minimum=0, maximum=100000),
        "to_buy_qty": args.number("to_buy_qty", minimum=0, maximum=10000) or 0.0,
        "notes": args.multiline("notes", max_len=1000),
    }


def _inventory_fields(app: App, args: PanelArgs) -> dict[str, object]:
    item_id = _optional_id(args, "item_id")
    if item_id is not None and app.db.item(item_id) is None:
        raise PanelError("That tracking-list item no longer exists")
    expiry = args.date("expiry")
    return {
        "name": args.text("name", max_len=120, required=True),
        "item_id": item_id,
        "qty": args.number("qty", minimum=0, maximum=100000, required=True) or 0.0,
        "unit": args.text("unit", max_len=20),
        "location": args.choice("location", LOCATIONS, default="Other"),
        "expiry": expiry.isoformat() if expiry else None,
        "min_qty": args.number("min_qty", minimum=0, maximum=100000) or 0.0,
        "barcode": args.text("barcode", max_len=40),
    }


def _linked_item(app: App, args: PanelArgs) -> int | None:
    item_id = _optional_id(args, "item_id")
    if item_id is not None and app.db.item(item_id) is None:
        raise PanelError("That tracking-list item no longer exists")
    return item_id


def _add_urls(app: App, urls: list[str], item_id: int | None) -> str:
    """Track store pages for one item (any shop: an unknown one becomes a custom vendor); each is read now."""

    # The label only counts the URLs, so two different adds share it: never refuse one as a repeat.
    app.enqueue(f"Add {len(urls)} product URLs", lambda: app.job_add_urls(urls, item_id), unique=False)
    return f"Adding and reading {len(urls)} product URL{'s' if len(urls) != 1 else ''}…"


def _inventory_item(app: App, row_id: int) -> int:
    """The tracking-list item of an inventory row, made from the row (and linked) when it has none."""

    row = app.db.inventory_row(row_id)
    if row is None:
        raise PanelError("That inventory row no longer exists")
    if row.item_id is not None and app.db.item(row.item_id) is not None:
        return row.item_id
    item_id = app.db.add_item(row.name)
    app.db.link_inventory(row.id, item_id)
    return item_id


def action(app: App, action_id: str, args: PanelArgs) -> str | None:  # noqa: PLR0911, PLR0912, PLR0915 - one dispatcher
    db = app.db
    try:
        # -- runs
        if action_id == "run.due":
            app.enqueue("Price check", app.job_due)
            return "Checking the product URLs that are due"
        if action_id == "run.validity":
            app.enqueue("Validity check", app.job_validity)
            return "Checking every vendor"
        if action_id == "run.fx":
            app.enqueue("Exchange rate", app.job_fx)
            return "Fetching today's exchange rate"
        # -- search
        if action_id == "search.run":
            query = args.text("q", max_len=80, required=True)
            app.enqueue("Vendor search", lambda: app.job_search(query))
            return f"Searching the vendors for '{query}'"
        if action_id == "search.clear":
            app.search_result = None
            return None
        if action_id == "search.link":
            vendor = db.vendor(_id(args, "vendor_id"))
            url = args.url("url")
            if vendor is None or not host_matches(vendor, url):
                raise PanelError("That search result no longer matches a vendor")
            item_id = _linked_item(app, args)
            if item_id is None:
                title = args.text("title", max_len=120) or url.rstrip("/").rsplit("/", 1)[-1][:120]
                size = units.parse_size(title)
                item_id = db.add_item(title, size=size.label if size else "")
            offer_id = db.add_offer(vendor.id, url, item_id=item_id)
            app.enqueue(f"Check product URL {offer_id}", lambda: app.job_check_offer(offer_id))
            return f"Tracking it at {vendor.name}"
        # -- items
        if action_id == "item.add":
            fields = _item_fields(args)
            item_id = db.add_item(**fields)  # type: ignore[arg-type]
            app.selected_item = item_id
            app.selected_from = "items"
            return f"Added {fields['name']}"
        if action_id == "item.edit":
            item_id = _id(args)
            db.update_item(item_id, **_item_fields(args))  # type: ignore[arg-type]
            return "Saved"
        if action_id == "item.buy":
            db.set_to_buy(_id(args), args.number("qty", minimum=0, maximum=10000) or 0.0)
            return "Saved"
        if action_id == "item.delete":
            item_id = _id(args)
            db.delete_item(item_id)
            if app.selected_item == item_id:
                app.selected_item = None
            return "Deleted"
        if action_id == "item.show":
            app.selected_item = _id(args)
            app.selected_from = "items"
            return None
        if action_id == "item.hide":
            app.selected_item = None
            return None
        # -- offers
        if action_id == "offer.add":
            return _add_urls(app, [args.url("url")], _linked_item(app, args))
        if action_id == "offer.edit":
            offer_id = _id(args)
            offer = db.offer(offer_id)
            url = args.url("url")
            vendor = db.vendor(offer.vendor_id) if offer else None
            if offer is None or vendor is None:
                raise PanelError("That product URL no longer exists")
            if not host_matches(vendor, url):
                raise PanelError(f"The address must stay on {vendor.name}'s site")
            typed = args.text("barcode", max_len=20)
            barcode = structured.gtin(typed)
            if typed and not barcode:
                raise PanelError("That is not a barcode: check the digits (8, 12, 13 or 14 of them)")
            db.update_offer(offer_id, url=url, item_id=_linked_item(app, args))
            # only what the user changed: the form sends back the value it showed
            if "barcode" in args and barcode != offer.barcode:
                db.set_barcode(offer_id, barcode)
            return "Saved; it is checked on the next run"
        if action_id == "offer.delete":
            db.delete_offer(_id(args))
            return "Deleted"
        if action_id == "offer.bulk":
            urls = _url_lines(args)
            return _add_urls(app, urls, _linked_item(app, args))
        if action_id == "offer.manual":
            offer = db.offer(_id(args))
            vendor = db.vendor(offer.vendor_id) if offer else None
            if offer is None or vendor is None:
                raise PanelError("That product URL no longer exists")
            price = args.number("price", minimum=0.01, maximum=100000, required=True) or 0.0
            regular = args.number("regular_price", minimum=0, maximum=100000)
            db.set_manual_price(
                offer.id,
                price=price,
                regular_price=regular if regular and regular > price else None,
                in_stock=args.flag("in_stock", default=True),
                currency=vendor.currency,
            )
            return "Price saved; it counts in the comparison until it is older than twice the parse interval"
        if action_id == "offer.check":
            offer_id = _id(args)
            app.enqueue(f"Check product URL {offer_id}", lambda: app.job_check_offer(offer_id))
            return "Checking…"
        # -- inventory
        if action_id == "inv.add":
            fields = _inventory_fields(app, args)
            urls = _url_lines(args, required=False)
            row_id = db.add_inventory(str(fields.pop("name")), **fields)  # type: ignore[arg-type]
            if urls:
                return "Added; " + _add_urls(app, urls, _inventory_item(app, row_id))
            return "Added"
        if action_id == "inv.edit":
            row_id = _id(args)
            fields = _inventory_fields(app, args)
            urls = _url_lines(args, required=False)
            db.update_inventory(row_id, name=str(fields.pop("name")), **fields)  # type: ignore[arg-type]
            if urls:
                return "Saved; " + _add_urls(app, urls, _inventory_item(app, row_id))
            return "Saved"
        if action_id == "inv.urls":
            urls = _url_lines(args)
            return _add_urls(app, urls, _inventory_item(app, _id(args)))
        if action_id == "inv.prices":
            row = db.inventory_row(_id(args))
            if row is None or row.item_id is None:
                raise PanelError("Add store URLs to this row first")
            app.selected_item = row.item_id
            app.selected_from = "inventory"
            return None
        if action_id == "inv.stock":
            expiry = args.date("expiry")
            qty = args.number("qty", minimum=0, maximum=100000, required=True) or 0.0
            db.adjust_inventory(_id(args), qty, reason="bought", expiry=expiry.isoformat() if expiry else None)
            return None
        if action_id == "inv.use":
            qty = args.number("qty", minimum=0, maximum=100000, required=True) or 0.0
            db.adjust_inventory(_id(args), -qty, reason="used")
            return None
        if action_id == "inv.adjust":
            delta = args.number("delta", minimum=-1000, maximum=1000, required=True) or 0.0
            db.adjust_inventory(_id(args), delta)
            return None
        if action_id == "inv.delete":
            db.delete_inventory(_id(args))
            return "Deleted"
        # -- vendors
        if action_id == "vendor.add":
            name = args.text("name", max_len=80, required=True)
            url = args.url("url").rstrip("/")
            country = args.choice("country", COUNTRIES)
            adapter = args.choice("adapter", ADAPTERS)
            key = "custom-" + re.sub(
                r"[^a-z0-9]+", "-", url.lower().removeprefix("https://").removeprefix("www.")
            ).strip("-")
            db.add_vendor(VendorSpec(key[:80], name, country, adapter, url, can_search=False))
            return f"Added {name}"
        if action_id == "vendor.edit":
            vendor = db.vendor(_id(args))
            if vendor is None:
                raise PanelError("That vendor no longer exists")
            outlets = OUTLETS.get(vendor.key)
            outlet = (
                args.choice("outlet", [u for u, _l in outlets], default="")
                if outlets
                else args.url("outlet", required=False)
            )
            postcode = args.text("postcode", max_len=6)
            if postcode and not re.fullmatch(r"\d{5,6}", postcode):
                raise PanelError("The postcode must be 5 (MY) or 6 (SG) digits")
            db.update_vendor(
                vendor.id,
                name=args.text("name", max_len=80, required=True),
                outlet=outlet,
                postcode=postcode,
                enabled=args.flag("enabled", default=vendor.enabled),
            )
            if not vendor.preset:
                country = args.choice("country", COUNTRIES, default=vendor.country)
                if country != vendor.country:
                    db.set_vendor_country(vendor.id, country)
                    return f"Saved; its prices are now in {CURRENCY[country]}"
            return "Saved"
        if action_id == "vendor.delete":
            db.delete_vendor(_id(args))
            return "Deleted"
        if action_id == "vendor.probe":
            vendor_id = _id(args)
            app.enqueue(f"Check vendor {vendor_id}", lambda: app.job_probe(vendor_id))
            return "Checking the vendor…"
    except DatabaseError as err:
        raise PanelError(str(err)) from err
    raise PanelError("Unknown action; reload the page")


# -- typeahead --------------------------------------------------------------------------------------------------
def options(app: App, source: str, query: str) -> list[dict[str, str]]:
    db = app.db
    if source == "items":
        return [option(i.id, i.name, " · ".join(x for x in (i.brand, i.size) if x)) for i in db.search_items(query)]
    return []
