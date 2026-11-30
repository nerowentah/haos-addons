# Grocery Price Tracker

This app tracks what your groceries cost across Malaysian and Singapore supermarkets and tells you where to buy them for the least. Everything is kept in a local SQLite database on Home Assistant.

## Installation

1. Go to **Settings → Apps → App store**, open **⋮ → Repositories** and add:
   ```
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
pricecatcher: true
pricecatcher_hour: 13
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
| `pricecatcher` | `true` | Import KPDN PriceCatcher for the areas chosen in the panel. |
| `pricecatcher_hour` | `13` | Hour of the daily PriceCatcher import. New data is published around noon. |
| `history_days` | `180` | Price history older than this is deleted (30-730). |
| `db_location` | `data` | `data`: `/data/prices.db`, which is part of the app's backups. `share`: `/share/grocery-price-tracker/prices.db`. Changing it takes effect after a restart and does not move an existing database. |
| `notify_on_failure` | `true` | Notify when an import fails. |
| `notify_on_price_drop` | `true` | Notify when an item reaches its target price. |
| `log_level` | `info` | `trace` … `fatal`. Applies without a restart. |

Changes to these options are picked up within about 30 seconds. You don't need to restart the app.

## Panel

- **Overview:** what there is to buy, the cheapest basket in RM and in S$, the next and last checks, and **Check a product URL**. Paste any `https://` product page there. It is read straight away, and **Save & track** adds it to the 7-day schedule.
- **Cheapest to buy:** this section works from the items with a quantity to buy. It shows the cheapest vendor for each item, the **cheapest split** across stores (each item where it is cheapest), and every store's total, the best single store first, with what it does not stock. Prices are only compared within one currency.
- **Tracking list:** your items, each with an optional brand, size, target price and quantity to buy. **Prices** shows every vendor's price (price, promotion, unit price, stock, last check) and a 30-day chart. **Search all vendors** searches the vendors that have a search; **Track** links a result to an item.
- **Product URLs:** one row per product page. **Add several URLs** takes one address per line, from any shops, for one tracking-list item: every shop's page for the same product. The item's **Prices** view then lists them cheapest first, with unit prices. **Enter price** stores a price you type in, for a shop that cannot be read. The columns are **Valid** (✓ when the last check read a price), the last check and its result, **Price changed** and **Next check**. **Check now** reads one at once.
- **Home inventory:** what is at home, where it is, when it expires and the least to keep. Link a row to a tracking-list item: when it drops below the minimum, the shortfall is added to what you need to buy.
- **Vendors & sources:** each vendor's status, outlet and postcode, and switches to turn vendors on and off. Here you can also choose the PriceCatcher areas (districts are much smaller than whole states), set the notification switches and pick the phones that get notified.

## How each vendor is read

| Vendor | How | Search |
| --- | --- | --- |
| Village Grocer (Bites) | Shopify `search/suggest.json`, then the product `.js` | yes |
| Jaya Grocer | Shopify `search/suggest.json`, then the product `.js` | yes |
| Cold Storage | Next.js page data of its search and product pages | yes |
| Sheng Siong | The site's own Meteor DDP methods | yes |
| Venus Beauty | Magento price boxes on its search and product pages | yes |
| FairPrice | schema.org JSON-LD on product pages | add by URL. Its site search is disallowed by robots.txt. |
| Lotus's | Product page data | add by URL. Its `/api/` is disallowed by robots.txt. |
| AEON (myAEON2go) | Product page data | add by URL. See *Blocked* below. |
| Your own vendor | Shopify JSON, or product page data (JSON-LD, Next.js, OpenGraph) | add by URL |

Village Grocer and Jaya Grocer run one storefront per outlet, and each outlet has its own prices. Pick yours with **Edit** on the vendor. These sites resolve a postcode in the browser, so the app cannot choose the outlet from the postcode alone.

**Blocked:** some sites answer automated clients with bot protection (DataDome, Imperva or a Cloudflare challenge), or disallow them in robots.txt. The app reports this in the vendor's status and on the product URL, and **does not try to get past it**. AEON currently does this. Use **Enter price** on its product URL to compare it anyway: the price counts until it is older than twice the parse interval, and the row shows ✎. Its physical stores are also covered by PriceCatcher.

## Good to know

- Prices are kept per vendor in their own currency. The unit price (per 100 g, per L or per piece) comes from the vendor when it states one, otherwise from the pack size in the product name.
- A product URL whose check fails keeps its last good price, but it is marked not valid and left out of the cheapest views until a check works again. The daily validity check retries it.
- PriceCatcher is Malaysia's price-surveillance data, published by KPDN and DOSM under CC BY 4.0. Its prices are from surveyed shelves, not online stores.
