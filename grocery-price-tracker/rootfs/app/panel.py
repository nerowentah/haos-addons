"""Grocery Price Tracker ingress panel: the view model, the CRUD forms and their actions."""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Sequence
from typing import TYPE_CHECKING

import compare
from db import COUNTRIES, CURRENCY, SYMBOL, DatabaseError, InventoryRow, Item, Offer, Vendor, VendorSpec
from pricecatcher import PREMISE_TYPES
from vendors import ADAPTERS, OUTLETS, host_matches
from webui import (
    PanelArgs,
    PanelError,
    badge,
    cell,
    chart,
    column,
    field,
    hero_item,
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
ITEM_ID = re.compile(r"\d{1,9}")
SHOWN_BASKET_STORES = 5
MAX_BULK_URLS = 40


def _money(currency: str, value: float | None) -> str:
    if value is None:
        return "-"
    return f"{SYMBOL.get(currency, currency)} {value:,.2f}"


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


def _urls_field() -> dict[str, object]:
    return field(
        "urls",
        "Product page addresses",
        "textarea",
        required=True,
        placeholder="https://www.venusbeauty.com.sg/…\nhttps://www.fairprice.com.sg/product/…",
        description=f"One https:// address per line (up to {MAX_BULK_URLS}), from any shops. Each is read now.",
    )


def _url_lines(args: PanelArgs) -> list[str]:
    urls: list[str] = []
    for index, line in enumerate(args.lines("urls", max_lines=MAX_BULK_URLS, max_len=2000), start=1):
        try:
            urls.append(PanelArgs({"url": line}).url("url"))
        except PanelError:
            raise PanelError(f"Line {index} is not an https:// address") from None
    if not urls:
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
        field("expiry", "Expiry date", "date", value=row.expiry if row else ""),
        field(
            "min_qty",
            "Keep at least",
            "number",
            value=row.min_qty if row else 0,
            minimum=0,
            step=1,
            description="Below this the linked item is added to the shopping list",
        ),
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
    fields.append(field("enabled", "Read this vendor", "checkbox", value=vendor.enabled))
    return fields


# -- view model ---------------------------------------------------------------------------------------------
def state(app: App) -> dict[str, object]:
    db = app.db
    items = db.items()
    offers = db.offers()
    vendors = db.vendors()
    inventory = db.inventory()
    by_vendor = {v.id: v for v in vendors}
    by_item = {i.id: i for i in items}
    pc_links = {i.id: db.item_pc_links(i.id) for i in items}
    codes = sorted({c for links in pc_links.values() for c in links})
    pc_all = db.latest_pc_prices(codes, PREMISE_TYPES)
    pc_prices = {iid: [p for p in pc_all if p.item_code in links] for iid, links in pc_links.items()}
    prices = compare.build(
        items, offers, vendors, inventory, pc_prices, parse_days=app.config.price_parse_days, now=app.clock()
    )
    baskets = compare.baskets(prices)
    sections = [
        {"title": "Overview", "icon": "mdi:cart", "cards": _overview_cards(app, prices, baskets, offers, vendors)},
        {"title": "Cheapest to buy", "icon": "mdi:basket", "cards": _cheapest_cards(prices, baskets)},
        {"title": "Tracking list", "icon": "mdi:format-list-checks", "cards": _tracking_cards(app, prices)},
        {"title": "Product URLs", "icon": "mdi:link-variant", "cards": [_offers_card(offers, by_vendor, by_item)]},
        {"title": "Home inventory", "icon": "mdi:fridge", "cards": [_inventory_card(inventory, by_item, app.clock())]},
        {"title": "Vendors & sources", "icon": "mdi:store", "cards": _vendor_cards(app, vendors)},
    ]
    to_buy = sum(1 for p in prices if p.need > 0)
    return {
        "title": TITLE,
        "subtitle": f"Version {app.version} · {len(items)} items tracked · {to_buy} to buy",
        "sections": sections,
    }


def _overview_cards(
    app: App,
    prices: Sequence[compare.ItemPrices],
    baskets: Sequence[compare.Basket],
    offers: Sequence[Offer],
    vendors: Sequence[Vendor],
) -> list[dict[str, object]]:
    db = app.db
    hero = [hero_item("To buy", sum(1 for p in prices if p.need > 0), "items")]
    hero.extend(
        hero_item(f"Cheapest basket ({SYMBOL.get(basket.currency, basket.currency)})", f"{basket.split_total:,.2f}")
        for basket in baskets
    )
    invalid = sum(1 for o in offers if o.valid is False)
    due = [o.next_check for o in offers if o.next_check]
    last_prices = db.last_run("prices")
    last_validity = db.last_run("validity")
    last_pc = db.last_run("pricecatcher")
    blocked = [v.name for v in vendors if v.enabled and v.status in {"blocked", "changed", "down"}]
    card: dict[str, object] = {
        "id": "overview",
        "title": "Prices",
        "icon": "mdi:tag",
        "subtitle": f"Every product URL is parsed again every {app.config.price_parse_days} days",
        "badge": badge("Working", "warn") if app.busy else badge("Idle", "ok"),
        "hero": hero,
        "stats": [
            stat("Product URLs", len(offers)),
            stat("Invalid URLs", invalid),
            stat("Next check", _when(min(due)) if due else "-"),
            stat("Last price run", _when(last_prices.finished) if last_prices else "-"),
            stat("Last validity check", _when(last_validity.finished) if last_validity else "-"),
            stat("PriceCatcher", _when(last_pc.finished) if last_pc else "Not run yet"),
        ],
        "actions": [
            button("run.due", "Check due now", icon="mdi:refresh"),
            button("run.validity", "Run validity check", icon="mdi:check-decagram"),
            button(
                "run.pricecatcher",
                "Import PriceCatcher",
                icon="mdi:database",
                disabled=not app.config.pricecatcher,
                reason="PriceCatcher is switched off",
            ),
        ],
    }
    if app.busy:
        card["notice"] = notice(f"{app.busy}…", "neutral")
    elif app.last_job:
        card["notice"] = notice(*app.last_job)
    elif blocked:
        card["notice"] = notice(f"Not readable right now: {', '.join(blocked)} (see Vendors & sources)", "warn")
    cards: list[dict[str, object]] = [card, _custom_url_card(app)]
    if app.search_result is not None:
        cards.append(_search_card(app))
    return cards


def _custom_url_card(app: App) -> dict[str, object]:
    check: list[dict[str, object]] = [
        button(
            "url.check",
            "Check a URL",
            icon="mdi:magnify",
            form=[
                field(
                    "url",
                    "Product page address",
                    "url",
                    required=True,
                    placeholder="https://www.example-shop.com/product/…",
                ),
            ],
            submit="Check",
        ),
    ]
    card: dict[str, object] = {
        "id": "custom-url",
        "title": "Check a product URL",
        "icon": "mdi:magnify",
        "subtitle": "Paste any https:// product page: it is read now, then you can save and track it",
        "actions": check,
    }
    found = app.url_result
    if found is None:
        card["empty"] = "Works with the 7 built-in vendors and with most other shops that publish product data."
        return card
    result = found.result
    if result.ok and result.product is not None:
        product = result.product
        currency = product.currency
        card["badge"] = badge("Price found", "ok")
        card["hero"] = [hero_item(product.title[:60] or "Price", _money(currency, product.price))]
        card["stats"] = [
            stat("Vendor", result.vendor_name),
            stat("Was", _money(currency, product.regular_price) if product.regular_price else "-"),
            stat("Unit price", _unit(result.unit_price, result.unit_label, currency) or "-"),
            stat("In stock", "-" if product.in_stock is None else "Yes" if product.in_stock else "No"),
            stat("Read with", product.method),
        ]
        card["actions"] = [
            button(
                "url.save",
                "Save & track",
                {"url": found.url},
                icon="mdi:plus",
                form=[_item_search()],
                form_title="Track this product",
                submit="Save",
            ),
            button("url.discard", "Discard", icon="mdi:close"),
            *check,
        ]
    else:
        text, tone = STATUS_TEXT.get(result.status, (result.status, "warn"))
        card["badge"] = badge(text, tone)
        card["notice"] = notice(f"{found.url}: {result.reason}", "error" if tone == "error" else "warn")
        card["actions"] = [button("url.discard", "Discard", icon="mdi:close"), *check]
    return card


def _search_card(app: App) -> dict[str, object]:
    found = app.search_result
    rows: list[dict[str, object]] = []
    errors: list[str] = []
    if found is not None:
        for vendor_id, vendor_name, products, error in found.found:
            if error:
                errors.append(f"{vendor_name}: {error}")
            for product in products[:10]:
                currency = product.currency or ("MYR" if ".my" in product.url else "SGD")
                rows.append(
                    table_row(
                        f"{vendor_id}:{product.url}",
                        {
                            "vendor": vendor_name,
                            "product": cell(
                                product.title, url=product.url if product.url.startswith("https://") else ""
                            ),
                            "price": cell(
                                _money(currency, product.price),
                                strong=True,
                                sub=f"was {_money(currency, product.regular_price)}" if product.regular_price else "",
                            ),
                            "stock": "-" if product.in_stock is None else "Yes" if product.in_stock else "No",
                        },
                        actions=[
                            button(
                                "search.link",
                                "Track",
                                {"vendor_id": str(vendor_id), "url": product.url},
                                icon="mdi:plus",
                                form=[_item_search()],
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
        "actions": [button("search.clear", "Clear", icon="mdi:close")],
    }
    if errors:
        card["notice"] = notice(" · ".join(errors)[:400], "warn")
    return card


def _cheapest_cards(prices: Sequence[compare.ItemPrices], baskets: Sequence[compare.Basket]) -> list[dict[str, object]]:
    wanted = [p for p in prices if p.need > 0]
    rows = []
    for entry in wanted:
        for currency in entry.currencies or ["-"]:
            best = entry.best(currency) if currency != "-" else None
            best_unit = entry.best_unit(currency) if currency != "-" else None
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
                            _money(currency, best.price) if best else "-",
                            strong=True,
                            sub=f"was {_money(currency, best.regular_price)}" if best and best.regular_price else "",
                        ),
                        "unit": cell(
                            _unit(best_unit.unit_price, best_unit.unit_label, currency) if best_unit else "-",
                            sub=best_unit.store if best_unit and best and best_unit.store != best.store else "",
                        ),
                    },
                )
            )
    cards: list[dict[str, object]] = [
        {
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
                ],
                rows,
                empty="Nothing to buy. Set 'To buy' on a tracking-list item.",
            ),
        }
    ]
    for basket in baskets:
        split_rows = [
            table_row(
                f"{store}:{name}",
                {
                    "store": store,
                    "item": cell(name, url=url if url.startswith("https://") else ""),
                    "qty": _qty(qty),
                    "total": _money(basket.currency, line),
                },
            )
            for store, lines in sorted(basket.split.items())
            for name, qty, line, url in lines
        ]
        single_rows = [
            table_row(
                store.store_key,
                {
                    "store": store.store,
                    "covered": f"{store.covered} of {basket.items}",
                    "total": cell(_money(basket.currency, store.total), strong=index == 0),
                    "missing": ", ".join(store.missing[:4]) + ("…" if len(store.missing) > 4 else ""),  # noqa: PLR2004
                },
                tone="ok" if index == 0 and not store.missing else "",
            )
            for index, store in enumerate(basket.single[:SHOWN_BASKET_STORES])
        ]
        best_single = basket.single[0] if basket.single else None
        cards.append(
            {
                "id": f"basket-{basket.currency}",
                "title": f"Basket in {SYMBOL.get(basket.currency, basket.currency)}",
                "icon": "mdi:basket",
                "subtitle": f"{basket.items} items with a price in {basket.currency}",
                "hero": [
                    hero_item("Cheapest split", _money(basket.currency, basket.split_total)),
                    hero_item(
                        "Best single store",
                        _money(basket.currency, best_single.total) if best_single else "-",
                    ),
                ],
                "table": table(
                    [
                        column("store", "Buy at"),
                        column("item", "Item"),
                        column("qty", "Qty", align="right"),
                        column("total", "Total", align="right"),
                    ],
                    split_rows,
                    title="Cheapest split (each item where it is cheapest)",
                ),
                "notice": notice(
                    f"One store: {best_single.store} covers {best_single.covered} of {basket.items} items for "
                    f"{_money(basket.currency, best_single.total)}"
                    + (f"; missing {', '.join(best_single.missing[:3])}" if best_single.missing else ""),
                    "neutral",
                )
                if best_single
                else None,
            }
        )
        cards.append(
            {
                "id": f"stores-{basket.currency}",
                "title": f"Stores compared ({SYMBOL.get(basket.currency, basket.currency)})",
                "icon": "mdi:store",
                "table": table(
                    [
                        column("store", "Store"),
                        column("covered", "Has"),
                        column("total", "Total", align="right"),
                        column("missing", "Missing"),
                    ],
                    single_rows,
                ),
            }
        )
    return cards


def _tracking_cards(app: App, prices: Sequence[compare.ItemPrices]) -> list[dict[str, object]]:
    rows = []
    for entry in prices[:MAX_ROWS]:
        item = entry.item
        best_my = entry.best(CURRENCY["MY"])
        best_sg = entry.best(CURRENCY["SG"])
        rows.append(
            table_row(
                str(item.id),
                {
                    "item": cell(item.name, sub=" · ".join(x for x in (item.brand, item.size, item.category) if x)),
                    "my": cell(
                        _money("MYR", best_my.price) if best_my else "-",
                        sub=best_my.store if best_my else "",
                        tone="ok" if best_my and item.target_price and best_my.price <= item.target_price else "",
                    ),
                    "sg": cell(
                        _money("SGD", best_sg.price) if best_sg else "-",
                        sub=best_sg.store if best_sg else "",
                        tone="ok" if best_sg and item.target_price and best_sg.price <= item.target_price else "",
                    ),
                    "prices": f"{sum(1 for r in entry.rows if r.usable)} / {len(entry.rows)}",
                    "need": _qty(entry.need) if entry.need else "-",
                },
                actions=[
                    button("item.show", "Prices", {"id": str(item.id)}, icon="mdi:chart-bar"),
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
    cards: list[dict[str, object]] = [
        {
            "id": "items",
            "wide": True,
            "title": "Tracking list",
            "icon": "mdi:format-list-checks",
            "subtitle": "Cheapest usable price per country; 'Prices' shows every vendor",
            "table": table(
                [
                    column("item", "Item"),
                    column("my", "Best RM", align="right"),
                    column("sg", "Best S$", align="right"),
                    column("prices", "Prices", align="right"),
                    column("need", "To buy", align="right"),
                ],
                rows,
                empty="Add the groceries you buy, then link product URLs or search the vendors.",
            ),
            "actions": [
                button(
                    "search.run",
                    "Search all vendors",
                    icon="mdi:magnify",
                    form=[field("q", "Search for", required=True, placeholder="fresh milk 1L")],
                    submit="Search",
                ),
                button(
                    "item.add", "Add item", icon="mdi:plus", form=_item_form(), form_title="Add to the tracking list"
                ),
            ],
        }
    ]
    selected = next((p for p in prices if p.item.id == app.selected_item), None)
    if selected is not None:
        cards.append(_item_detail_card(app, selected))
    return cards


def _item_detail_card(app: App, entry: compare.ItemPrices) -> dict[str, object]:
    item = entry.item
    rows = []
    best = {c: entry.best(c) for c in entry.currencies}
    for row in entry.rows:
        is_best = best.get(row.currency) is row
        rows.append(
            table_row(
                f"{row.store_key}:{row.offer_id}",
                {
                    "store": cell(
                        row.store,
                        sub="PriceCatcher" if row.kind == "pricecatcher" else "",
                        url=row.url if row.url.startswith("https://") else "",
                    ),
                    "price": cell(
                        _money(row.currency, row.price),
                        strong=is_best,
                        tone="ok" if is_best else "",
                        sub=f"was {_money(row.currency, row.regular_price)}" if row.regular_price else "",
                    ),
                    "unit": _unit(row.unit_price, row.unit_label, row.currency) or "-",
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
    pc_links = app.db.item_pc_links(item.id)
    pc_label = app.db.pc_item_name(pc_links[0]) if pc_links else ""
    return {
        "id": f"item-{item.id}",
        "wide": True,
        "title": f"Prices: {item.name}",
        "icon": "mdi:chart-bar",
        "subtitle": "Every vendor's price (greyed out: not used for the cheapest view)",
        "table": table(
            [
                column("store", "Store"),
                column("price", "Price", align="right"),
                column("unit", "Unit price"),
                column("stock", "In stock"),
                column("checked", "Checked"),
            ],
            rows,
            empty="No prices yet: add a product URL, track a search result or link a PriceCatcher item.",
        ),
        "chart": chart(
            "Cheapest price, last 30 days",
            sorted(daily.items()),
            "",
            f"{len(daily)} day{'s' if len(daily) != 1 else ''} with a price",
        ),
        "stats": [stat("PriceCatcher item", pc_label or "Not linked"), stat("Target", item.target_price)],
        "actions": [
            button(
                "offer.bulk",
                "Add product URLs",
                {"item_id": str(item.id)},
                icon="mdi:link-variant",
                form=[_urls_field()],
                form_title=f"Product URLs for {item.name}",
                submit="Add and read",
            ),
            button(
                "item.pc_link",
                "Link PriceCatcher",
                {"id": str(item.id)},
                icon="mdi:database",
                form=[
                    field(
                        "pc_item",
                        "PriceCatcher item",
                        "search",
                        source="pc_items",
                        value=str(pc_links[0]) if pc_links else "",
                        value_label=pc_label,
                        description="Malaysia only; leave empty to unlink",
                    )
                ],
                form_title=f"PriceCatcher item for {item.name}",
            ),
            button("item.hide", "Close", icon="mdi:close"),
        ],
    }


def _offers_card(offers: Sequence[Offer], by_vendor: dict[int, Vendor], by_item: dict[int, Item]) -> dict[str, object]:
    rows = []
    for offer in offers[:MAX_ROWS]:
        vendor = by_vendor.get(offer.vendor_id)
        item = by_item.get(offer.item_id) if offer.item_id is not None else None
        currency = offer.currency or (vendor.currency if vendor else "")
        rows.append(
            table_row(
                str(offer.id),
                {
                    "product": cell(
                        offer.title or offer.url,
                        url=offer.url,
                        sub=f"{vendor.name if vendor else '?'} · {item.name if item else 'not linked'}",
                    ),
                    "price": cell(
                        _money(currency, offer.price),
                        strong=True,
                        sub=f"was {_money(currency, offer.regular_price)}" if offer.regular_price else "",
                    ),
                    "valid": cell(
                        "✎" if offer.manual else "✓" if offer.valid else "✗" if offer.valid is False else "?",
                        tone="ok" if offer.valid else "error" if offer.valid is False else "off",
                        sub="entered by hand" if offer.manual else STATUS_TEXT.get(offer.status, (offer.status, ""))[0],
                    ),
                    "checked": cell(_when(offer.last_checked), sub=offer.status_reason[:120]),
                    "changed": _when(offer.last_changed),
                    "next": _when(offer.next_check),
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
    return {
        "id": "offers",
        "wide": True,
        "title": "Product URLs",
        "icon": "mdi:link-variant",
        "subtitle": "One row per product page; valid = the last check read a price",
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
            empty="No product URLs yet.",
        ),
        "actions": [
            button(
                "offer.add",
                "Add product URL",
                icon="mdi:plus",
                form=[field("url", "Product page address", "url", required=True), _item_search()],
                submit="Add",
            ),
            button(
                "offer.bulk",
                "Add several URLs",
                icon="mdi:link-variant",
                form=[_urls_field(), _item_search(description="The product these links are for, e.g. one hand soap")],
                form_title="Product URLs for one product",
                submit="Add and read",
            ),
        ],
    }


def _inventory_card(rows: Sequence[InventoryRow], by_item: dict[int, Item], now: dt.datetime) -> dict[str, object]:
    today = now.astimezone().date()
    table_rows = []
    low = expiring = 0
    for row in rows[:MAX_ROWS]:
        item = by_item.get(row.item_id) if row.item_id is not None else None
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
        table_rows.append(
            table_row(
                str(row.id),
                {
                    "name": cell(row.name, sub=f"→ {item.name}" if item else ""),
                    "qty": cell(
                        f"{_qty(row.qty)} {row.unit}".strip(),
                        tone="warn" if row.low else "",
                        sub=f"keep {_qty(row.min_qty)}" if row.min_qty else "",
                    ),
                    "location": row.location,
                    "expiry": cell(_when(row.expiry), tone=expiry_tone, sub=expiry_sub),
                },
                actions=[
                    button("inv.adjust", "Add one", {"id": str(row.id), "delta": "1"}, icon="mdi:plus"),
                    button(
                        "inv.adjust",
                        "Use one",
                        {"id": str(row.id), "delta": "-1"},
                        icon="mdi:minus",
                        disabled=row.qty <= 0,
                        reason="None left",
                    ),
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
                ],
            )
        )
    card: dict[str, object] = {
        "id": "inventory",
        "wide": True,
        "title": "Home inventory",
        "icon": "mdi:fridge",
        "subtitle": "What is at home; link a row to a tracked item to restock it automatically",
        "table": table(
            [
                column("name", "Item"),
                column("qty", "Qty", align="right"),
                column("location", "Where"),
                column("expiry", "Expires"),
            ],
            table_rows,
            empty="Nothing in the inventory yet.",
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
    return card


def _vendor_cards(app: App, vendors: Sequence[Vendor]) -> list[dict[str, object]]:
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
                        sub=f"{vendor.country} · {vendor.adapter}"
                        + (" · search" if vendor.can_search else " · by URL"),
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
    vendors_card: dict[str, object] = {
        "id": "vendors",
        "wide": True,
        "title": "Vendors",
        "icon": "mdi:store",
        "subtitle": "Read through their own APIs or page data; robots.txt and rate limits are respected",
        "table": table(
            [
                column("vendor", "Vendor"),
                column("outlet", "Outlet"),
                column("status", "Status"),
                column("checked", "Checked"),
            ],
            rows,
        ),
        "toggles": [
            switch(
                f"vendor:{v.id}",
                v.name,
                v.enabled,
                f"{v.country} · {v.base_url.removeprefix('https://')}",
                icon="mdi:store",
            )
            for v in vendors
        ],
        "toggles_label": "Vendors on / off",
        "actions": [
            button(
                "vendor.add",
                "Add a vendor",
                icon="mdi:plus",
                form=[
                    field("name", "Name", required=True),
                    field("url", "Shop address", "url", required=True, placeholder="https://shop.example.com"),
                    field(
                        "country",
                        "Country",
                        "select",
                        required=True,
                        value="MY",
                        options=[("MY", "Malaysia (RM)"), ("SG", "Singapore (S$)")],
                    ),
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
        ],
    }
    if missing_postcode:
        vendors_card["notice"] = notice(
            f"Set postcode_my / postcode_sg in the Configuration tab for {', '.join(missing_postcode)}", "warn"
        )
    areas = app.db.areas()
    area_rows = [
        table_row(
            str(a.id),
            {"area": a.label},
            actions=[button("area.delete", "Remove", {"id": str(a.id)}, icon="mdi:delete", danger=True)],
        )
        for a in areas
    ]
    last_pc = app.db.last_run("pricecatcher")
    pricecatcher_card: dict[str, object] = {
        "id": "pricecatcher",
        "title": "KPDN PriceCatcher (Malaysia)",
        "icon": "mdi:database",
        "subtitle": "Official prices from supermarkets and hypermarkets, data.gov.my (CC BY 4.0)",
        "stats": [
            stat("Stores known", app.db.premise_count()),
            stat("Prices kept", app.db.pc_price_count()),
            stat("Last import", _when(last_pc.finished) if last_pc else "-"),
            stat("Result", last_pc.message[:60] if last_pc else "-"),
        ],
        "table": table(
            [column("area", "Areas imported")],
            area_rows,
            empty="No area yet: add the districts you shop in (a whole state is much larger).",
        ),
        "actions": [
            button(
                "area.add",
                "Add area",
                icon="mdi:plus",
                form=[
                    field(
                        "area",
                        "State or district",
                        "search",
                        source="areas",
                        required=True,
                        description="The list fills after the first import",
                    ),
                ],
                form_title="Add a PriceCatcher area",
            ),
        ],
    }
    if not config.pricecatcher:
        pricecatcher_card["notice"] = notice("PriceCatcher is switched off in the settings below", "neutral")
    settings: dict[str, object] = {
        "id": "settings",
        "title": "Settings",
        "icon": "mdi:cog",
        "subtitle": "Postcodes, the parse interval and the database location are in the Configuration tab",
        "stats": [
            stat("Postcode MY", config.postcode_my or "not set"),
            stat("Postcode SG", config.postcode_sg or "not set"),
            stat("Parse every", config.price_parse_days, "days"),
            stat("Database", str(config.db_path)),
        ],
        "toggles": [
            switch(
                "opt:pricecatcher",
                "PriceCatcher import",
                config.pricecatcher,
                f"Daily after {config.pricecatcher_hour}:00",
                icon="mdi:database",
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
    phones: dict[str, object] = {
        "id": "phones",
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
    return [vendors_card, pricecatcher_card, settings, phones]


# -- toggles ---------------------------------------------------------------------------------------------------
OPTION_TOGGLES = {
    "opt:pricecatcher": "pricecatcher",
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
    }


def _linked_item(app: App, args: PanelArgs) -> int | None:
    item_id = _optional_id(args, "item_id")
    if item_id is not None and app.db.item(item_id) is None:
        raise PanelError("That tracking-list item no longer exists")
    return item_id


def _add_offer(app: App, url: str, item_id: int | None) -> str:
    vendor = app.checker.vendor_for_url(url)
    if vendor is None:
        raise PanelError("That site is not one of the vendors: use 'Check a URL' to read and save it")
    offer_id = app.db.add_offer(vendor.id, url, item_id=item_id)
    app.enqueue(f"Check product URL {offer_id}", lambda: app.job_check_offer(offer_id))
    return f"Added to {vendor.name}; reading the price now"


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
        if action_id == "run.pricecatcher":
            app.enqueue("PriceCatcher import", app.job_pricecatcher)
            return "Importing PriceCatcher (a 45 MB file; takes a minute)"
        # -- custom URL
        if action_id == "url.check":
            url = args.url("url")
            app.enqueue("Custom URL check", lambda: app.job_check_url(url))
            return "Reading the page…"
        if action_id == "url.save":
            found = app.url_result
            url = args.url("url")
            if found is None or found.url != url:
                raise PanelError("Check the URL again first")
            app.checker.save_url(url, _linked_item(app, args), found.result)
            app.url_result = None
            return "Saved: it is checked again on the regular schedule"
        if action_id == "url.discard":
            app.url_result = None
            return None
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
            offer_id = db.add_offer(vendor.id, url, item_id=_linked_item(app, args))
            app.enqueue(f"Check product URL {offer_id}", lambda: app.job_check_offer(offer_id))
            return f"Tracking it at {vendor.name}"
        # -- items
        if action_id == "item.add":
            fields = _item_fields(args)
            item_id = db.add_item(**fields)  # type: ignore[arg-type]
            app.selected_item = item_id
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
            return None
        if action_id == "item.hide":
            app.selected_item = None
            return None
        if action_id == "item.pc_link":
            db.set_item_pc_link(_id(args), _optional_id(args, "pc_item"))
            return "Saved"
        # -- offers
        if action_id == "offer.add":
            return _add_offer(app, args.url("url"), _linked_item(app, args))
        if action_id == "offer.edit":
            offer_id = _id(args)
            offer = db.offer(offer_id)
            url = args.url("url")
            vendor = db.vendor(offer.vendor_id) if offer else None
            if offer is None or vendor is None:
                raise PanelError("That product URL no longer exists")
            if not host_matches(vendor, url):
                raise PanelError(f"The address must stay on {vendor.name}'s site")
            db.update_offer(offer_id, url=url, item_id=_linked_item(app, args))
            return "Saved; it is checked on the next run"
        if action_id == "offer.delete":
            db.delete_offer(_id(args))
            return "Deleted"
        if action_id == "offer.bulk":
            urls = _url_lines(args)
            for_item = _linked_item(app, args)
            app.enqueue(f"Add {len(urls)} product URLs", lambda: app.job_add_urls(urls, for_item))
            return f"Adding and reading {len(urls)} product URLs…"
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
            db.add_inventory(str(fields.pop("name")), **fields)  # type: ignore[arg-type]
            return "Added"
        if action_id == "inv.edit":
            fields = _inventory_fields(app, args)
            db.update_inventory(_id(args), name=str(fields.pop("name")), **fields)  # type: ignore[arg-type]
            return "Saved"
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
            return "Saved"
        if action_id == "vendor.delete":
            db.delete_vendor(_id(args))
            return "Deleted"
        if action_id == "vendor.probe":
            vendor_id = _id(args)
            app.enqueue(f"Check vendor {vendor_id}", lambda: app.job_probe(vendor_id))
            return "Checking the vendor…"
        # -- areas
        if action_id == "area.add":
            raw = args.text("area", max_len=120, required=True)
            state_name, _sep, district = raw.partition("|")
            if (state_name, district) not in {(s, d) for s, d in db.districts()} | {(s, "") for s in db.states()}:
                raise PanelError("Pick a state or district from the list")
            db.add_area(state_name, district)
            return "Added; it is imported on the next PriceCatcher run"
        if action_id == "area.delete":
            db.delete_area(_id(args))
            return "Removed"
    except DatabaseError as err:
        raise PanelError(str(err)) from err
    raise PanelError("Unknown action; reload the page")


# -- typeahead --------------------------------------------------------------------------------------------------
def options(app: App, source: str, query: str) -> list[dict[str, str]]:
    db = app.db
    if source == "items":
        return [option(i.id, i.name, " · ".join(x for x in (i.brand, i.size) if x)) for i in db.search_items(query)]
    if source == "pc_items":
        return [option(code, f"{name} ({unit})", category) for code, name, unit, category in db.search_pc_items(query)]
    if source == "areas":
        needle = query.strip().lower()
        out = [option(f"{s}|", f"{s} (whole state)") for s in db.states() if needle in s.lower()]
        out += [option(f"{s}|{d}", f"{d}, {s}") for s, d in db.districts() if needle in f"{d} {s}".lower()]
        return out[:50]
    return []
