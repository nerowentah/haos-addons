# Grocery Price Tracker

This app tracks what your groceries cost across Malaysian and Singapore supermarkets and tells you where to buy them for the least. Everything is kept in a local SQLite database on Home Assistant.

## Installation

1. Go to **Settings → Apps → App store**, open **⋮ → Repositories** and add:

   ```text
   https://github.com/nerowentah/haos-addons
   ```

2. Install **Grocery Price Tracker**.
3. In **Configuration**, set `postcode_my` and/or `postcode_sg`. Leave out the country you don't shop in.
4. **Start** the app and open **Grocery Prices** from the sidebar. Only administrators see it.

## Configuration

```yaml
postcode_my: "50000"
postcode_sg: ""
price_parse_days: 7
validity_check_hour: 4
history_days: 180
db_location: data
notify_on_failure: true
notify_on_price_drop: true
```

| Option | Default | Description |
| --- | --- | --- |
| `postcode_my` | empty | 5-digit Malaysian postcode for the vendors that price by location. A vendor can override it in the panel. |
| `postcode_sg` | empty | 6-digit Singapore postal code. |
| `price_parse_days` | `7` | Every tracked product URL is read again this often (1-30 days). The checks are spread over the period. |
| `validity_check_hour` | `4` | Hour of the daily validity check (0-23). |
| `history_days` | `180` | Price history older than this is deleted (30-730). |
| `db_location` | `data` | `data`: `/data/prices.db`, which is part of the app's backups. `share`: `/share/grocery-price-tracker/prices.db`. Changing it takes effect after a restart and does not move an existing database. |
| `fx` | `true` | Fetch the SGD/MYR exchange rate once a day, so every price is also shown converted. |
| `fx_hour` | `10` | Hour of the day (0-23) for the exchange rate update. |
| `display_currency` | `MYR` | The currency for **Cheapest anywhere**, the comparison across both countries: `MYR` or `SGD`. |
| `notify_on_failure` | `true` | Notify when an import fails. |
| `notify_on_price_drop` | `true` | Notify when an item reaches its target price. |
| `log_level` | `info` | `trace` … `fatal`. Applies without a restart. |

Changes to these options are picked up within about 30 seconds. You don't need to restart the app.

## Panel

Every section has the same layout: one wide card with its buttons in the header, a row of figures, a table with each row's own buttons, and a line for anything that needs attention.

- **Overview:** what there is to buy, the cheapest basket in RM and in S$, the cheapest anywhere, the exchange rate and the next check.
- **Cheapest to buy:** this section works from the items with a quantity to buy. It shows the cheapest vendor for each item, the **cheapest split** across stores (each item where it is cheapest), and every store's total, the best single store first, with what it does not stock. Prices are ranked within one currency; **Cheapest anywhere** converts with the day's exchange rate and is marked ≈.
- **Pages:** the panel has two tabs. **Price comparison** holds the table below and *Cheapest to buy at each store*; **Overview & settings** holds everything else.
- **Price comparison:** your items, one row each, laid out like a spreadsheet and a price-comparison site. Click a column heading to sort by it (click again to reverse, a third time to clear); the **Store** dropdown shows only one store's column next to the item and the cheapest price. A green **Cheapest!** column shows the lowest price anywhere (converted to your display currency, with the store), then every store follows side by side, tinted green where it is cheapest and red where it is dearest, **N/A** where there is no product page (**Blocked**, **Gone**, **Unreadable**, **Failed** or **Waiting** where its page could not be read) and **promo** on promotion prices. Each cell shows the pack size and unit price when they are known. **Cheapest!** goes by unit price when every price of the item has a size in the same unit, and by pack price otherwise (marked *sizes differ*). A store with no price for any item has no column. The item and cheapest columns stay put while you scroll sideways. The search box above it filters the rows as you type (item name, brand, size, category or store); press **Enter** to search every shop online for that word (the results take a minute or two, as each shop is asked at most once a minute), and **Track** a result to add it (with no item picked, a new item is made from the product's name). **Cheapest to buy at each store** lists, per store, the items where it has the lowest price (within RM or within S$), the quantity to buy with its total and the next-best store's price; its **Store** dropdown switches stores. Each item has an optional brand, size, target price and quantity to buy. **Prices** shows every vendor's price (price, promotion, unit price, stock, last check) and a 30-day chart. **Search all vendors** searches the vendors that have a search; **Track** links a result to an item.
- **Product URLs:** one row per product page, with the product's barcode (UPC / EAN) where known. **Add several URLs** takes one address per line, from any shops, for one tracking-list item: every shop's page for the same product. The item's **Prices** view then lists them cheapest first, with unit prices. **Enter price** stores a price you type in, for a shop that cannot be read. The columns are **Valid** (✓ when the last check read a price), the last check and its result, **Price changed** and **Next check**. **Check now** reads one at once.
- **Home inventory** (modelled on what Grocy and Homebox do best): what is at home, where it is, its best-before date, an optional barcode and the least to keep. **Bought** adds a quantity (with the new best-before date; the earlier date is kept when stock already expires sooner) and **Use** takes a quantity away, never below zero. The table sorts by any column, filters by **Place**, and its search box also finds a barcode, so a USB scanner can type into it. **To buy** is what is missing to reach the minimum (it also feeds the shopping list), **Worth** is the quantity at the cheapest current price (the card adds up the stock value), and the **Stock journal** below lists what was bought, used or corrected (kept for the history days). For things you buy again and again, paste the store pages (one per line, from any shops) in the row's form or with **Add store URLs**: the row gets a tracking-list item of its own, every page is read now and on the regular schedule, and the row shows where it is cheapest right now. When a row drops below the minimum, the shortfall is added to what you need to buy.
- **Vendors & sources:** each vendor's country, status, outlet and postcode (**Edit** turns a vendor on or off, and sets a custom vendor's country). The exchange rate card shows today's rate both ways and its history. Here you can also set the notification switches and pick the phones that get notified.

## Barcodes

Each product URL can carry the product's barcode. FairPrice publishes it, Venus Beauty names its product pictures after it, and a custom shop is read where its page states one. Village Grocer, Jaya Grocer and Cold Storage publish none: scan or type the barcode from the pack with **Edit** on the product URL. A barcode you enter is kept; clear the field to take the shop's again.

The item's **Prices** view shows each store's barcode, and the search boxes of the comparison and the home inventory find them. When one item has two different barcodes it is marked **barcodes differ**: often a regional pack (Malaysia and Singapore), sometimes another size or variant, or a wrong link. The mark does not change which price is cheapest.

## How each vendor is read

| Vendor | How | Search |
| --- | --- | --- |
| Village Grocer (Bites) | Shopify `search/suggest.json`, then the product page and `.js` | yes |
| Jaya Grocer | Shopify `search/suggest.json`, then the product page and `.js` | yes |
| Cold Storage | Next.js page data of its search and product pages | yes |
| Venus Beauty | Magento price boxes on its search and product pages | yes |
| FairPrice | schema.org JSON-LD on product pages | add by URL. Its site search is disallowed by robots.txt. |
| Lotus's | Product page data | add by URL. Its `/api/` is disallowed by robots.txt. |
| AEON (myAEON2go) | Product page data | add by URL. See *Blocked* below. |
| The Meat Club | Shopify `search/suggest.json`, then the product `.js` | yes |
| Your own vendor | Shopify JSON, or product page data (JSON-LD, Next.js, OpenGraph) | add by URL |

Village Grocer and Jaya Grocer run one storefront per outlet, and each outlet has its own prices. Pick yours with **Edit** on the vendor. These sites resolve a postcode in the browser, so the app cannot choose the outlet from the postcode alone.

**Rate limit:** the app sends at most one request a minute to each shop, robots.txt included. A run takes the shops in turn, so many URLs at one shop take about a minute each, while different shops are read side by side.

**Retries:** when a store says to slow down (HTTP 429 or 503), the app waits the time the store names and reads the page again in the same run, if the wait is short (up to 3 minutes for most stores, 5 for Lotus's and custom shops). A longer wait is only scheduled. With no time named, the store's default applies (60 to 300 s). A network or server error is retried once after a minute. A wall, a missing page or a changed page is never retried in the same run. A page that fails is read again a day later (after a 429, first when the store asked), and one that keeps failing only once per parse interval.

**Blocked:** some sites answer automated clients with bot protection (DataDome, Imperva or a Cloudflare challenge), or disallow them in robots.txt (a `robots.txt` that is missing or refused has no rules). The app reports this in the vendor's status and on the product URL, and **does not try to get past it**. AEON currently does this (DataDome). Use **Enter price** on its product URL to compare it anyway: the price counts until it is older than twice the parse interval, and the row shows ✎.

## Good to know

- **A price is in the currency of its store's country.** A page that claims another currency is not believed, because shop systems often report their base currency. A custom shop on a `.my` or `.sg` address takes that country; on another address (such as `.com`) the page's MYR or SGD decides, and you can change it with **Edit**.
- **Exchange rate:** the daily SGD/MYR rate comes from ExchangeRate-API's free aggregated market rate, then the European Central Bank (Frankfurter) and Bank Negara Malaysia as fallbacks. BNM's API answers some automated clients with a Cloudflare challenge; that is reported, not worked around. A converted price is always marked ≈.
- Prices are kept per vendor in their own currency. The unit price (per 100 g, per L or per piece) comes from the vendor when it states one, otherwise from the pack size in the product name.
- A product URL whose check fails keeps its last good price, but it is marked not valid and left out of the cheapest views until a check works again. The daily validity check retries it, until it has failed twice in a row; after that it waits for its next check.
