# Changelog

## 0.9.5

- Rebuilt on the latest Home Assistant base image (2026.12.0). Nothing else changes.

## 0.9.4

- **A refused `robots.txt` no longer blocks the whole shop.** When a shop answers 401 or 403 for the file
  itself, the app treats it as having no rules, as the robots standard (RFC 9309) does. Rules in a file it can
  read are still followed, still at one request a minute. FairPrice pages are read again.

## 0.9.3

- Adding store pages no longer fails with "already running" while another add is waiting. Before, **Add** on
  the inventory saved the row and then reported the error, so trying again made a second row.

## 0.9.2

- **Lighter panel.** While nothing changes, an open panel gets a very short answer on each 5-second refresh, not the whole page again. The panel also starts without a host name lookup, and it clears a "Cannot reach the app" message as soon as the app answers.
- The code for live options and phone switches is now shared by the apps. It works as before.

## 0.9.1

- **Venus Beauty barcodes are read.** Its pages name a placeholder picture first, which hid the product's.
- **Restarting the app no longer marks pages Unreachable.** A page that was waiting its turn when the app stopped keeps its earlier result and is read later.

## 0.9.0

- **Barcodes (UPC / EAN) per product URL.** Read from FairPrice, Venus Beauty and custom shops that publish them; scan or type the others with **Edit**. The **Prices** view shows them, the search boxes find them, and an item whose stores have different barcodes is marked **barcodes differ**.
- **A delisted Shopify product now says Gone.** Before, Jaya Grocer and Village Grocer pages that no longer exist could stay at "Slowed down".

## 0.8.0

- **A page that keeps failing is read less often.** A store's short wait is used once, then the page is read again a day later, then once per parse interval. Before, a page answering 429 was read again every few minutes, for weeks.
- **The daily validity check no longer marks stores Unreachable** because retrying failed pages used up its requests: every store is checked first, and one it could not reach keeps its earlier status.
- **Cheapest! compares pack sizes fairly.** Where every price of an item has a pack size in the same unit, the best buy is picked by unit price; otherwise by pack price, marked "sizes differ". Store cells show the size and unit price.
- **Comparison table:** a store with no price for any item is left out, and a cell says Blocked, Gone, Unreadable, Failed or Waiting instead of N/A when its page could not be read.
- A check with failures shows as a warning, and the log names each page that was not read and why.
- A product the store's search misses by its full address is searched again with fewer words. Tracking parameters are dropped from added product URLs.

## 0.7.5

- Rebuilt on the latest Home Assistant base image (2026.11.1). Nothing else changes.

## 0.7.4

- **Exit button.** The panel header has an Exit button that returns to this app's page in Home Assistant.

## 0.7.3

- **Security:** rebuilt with the Alpine security updates the earlier image missed (Python 3.14.11, SQLite 3.54.1). Nothing else changes.

## 0.7.2

- **A rate-limited page is retried in the same run.** When a store answers HTTP 429 or 503, the app waits the time the store names (its `Retry-After`) and reads the page again, as long as that wait is short; a longer wait is only scheduled, as before. A 429 with no time uses the store's own default wait, and a network error or server error is retried once after a minute. Each store has its own rule (waits and tries): Jaya Grocer, Village Grocer and The Meat Club 120 s and 3 reads; Cold Storage 90 s and 3; FairPrice 120 s and 2; Venus Beauty 60 s and 3; Lotus's 1 read; other shops 300 s and 2. Walls (AEON, Imperva, Cloudflare), missing pages and changed pages are never retried. The one-request-per-store-per-minute limit is unchanged.

## 0.7.1

- **Sheng Siong is removed.** Its site answers automated clients with Imperva bot protection, which this app does not try to get past. The store, its product URLs and their price history are deleted on start, and the websocket client it needed is gone from the image.
- Unfilled price-comparison cells are not failures: a cell shows N/A when that store has no product URL for the item (add one, or search the store). AEON and Lotus's cannot be read automatically; enter their prices by hand.

## 0.7.0

- **Home inventory upgrade**, after the best-rated self-hosted tools (Grocy for consumables, Homebox for places): **Bought** and **Use** take a quantity (Bought also takes the best-before date; the earlier date is kept when stock already expires sooner), an optional **barcode** per row that the search box finds (a USB scanner types into it), a **Place** dropdown, sortable columns, a **To buy** column (what is missing to reach the minimum), a **Worth** column and a **Stock value** figure at the cheapest current prices, and a **Stock journal** of what was bought, used or corrected. The database moves to schema 5 on start (adds the barcode column and the journal).

## 0.6.1

- **Only stores the app can read are built in.** Mydin, Giant (Malaysia) and Giant (Singapore) are removed again (their sites serve no readable prices); one that already has product URLs is kept, so no price you entered is lost.
- **Added The Meat Club** (Singapore, Shopify): search and price refresh work like Village Grocer and Jaya Grocer.

## 0.6.0

- **The price comparison is its own page.** The panel now has two tabs: **Price comparison** and **Overview & settings** (the overview, cheapest to buy, product URLs, home inventory and vendors).
- **The comparison works like a spreadsheet:** click a column heading to sort (again to reverse, a third time to clear), pick one store in the **Store** dropdown to see only its column, and use the search box (Enter still searches every shop online).
- **Cheapest to purchase at each store:** a new table lists, for every store, the items where it has the lowest price (RM with RM, S$ with S$), what you would pay for the quantity to buy, and what the next-best store charges. Switch stores with its dropdown.
- **More stores:** Mydin, Giant (Malaysia) and Giant (Singapore) are added as stores whose prices you enter by hand (withdrawn in 0.6.1). AEON (myAEON2go) still answers with DataDome bot protection; the app does not try to get past it, so enter its prices by hand too.
- Shared panel update: tabs, sortable headings and dropdown filters for tables.
- **Removed KPDN PriceCatcher** (its shelf prices were not relevant to online stores). Its options are ignored if still set, and its tables are dropped from the database.
- The daily history cleanup now runs with the validity check.

## 0.5.0

- **Search in the price comparison.** Type in the box above the table and the rows filter as you type, by item name, brand, size, category or store; for example, "jaya" shows everything Jaya Grocer has a price for. Press **Enter**, or the **Search** button shown when nothing matches, to search every shop online for that word. The results show right under the table after a minute or two, because the app asks each shop at most once a minute.
- **Track a search result without picking an item first:** a new item is made from the product's name and size, so it shows up in the price comparison straight away.
- A long web address in a message now wraps instead of running past the card on a phone.

## 0.4.2

- **One request a minute per shop.** The app now waits 60 seconds between two requests to the same shop (it was 5 seconds). This covers robots.txt, product pages, searches and Sheng Siong's method calls.
- Due price checks take the shops in turn, so a wait for one shop overlaps the work on the others. A search across all vendors reads every robots.txt first, so the per-shop waits run side by side.
- Stopping the app no longer waits out a pending gap.

## 0.4.1

- The **Recent runs** table is removed from the overview.

## 0.4.0

- **Price comparison matrix**, laid out like a price-comparison site: one row per item, a green **Cheapest!** column (price, store and area) and then every store side by side. In each row the cheapest store is tinted green and the dearest red (compared in your display currency with the day's exchange rate). **N/A** marks a store without that item, and **promo** marks a promotion price. The item and cheapest columns stay in place while the stores scroll sideways, and the table ends with when it was last updated.
- **PriceCatcher shops of a chain share a column** with that chain's online store (Lotus's, AEON, Jaya Grocer, Village Grocer). The cheapest shop's area is shown under the price, and other chains get columns of their own.
- **Price comparison** is now the second section, right after the overview; it replaces the tracking-list table and keeps its row buttons.
- Tables no longer make the page wider than a phone screen.

## 0.3.0

- **Prices are in the currency of the store's country.** Jaya Grocer showed S$ because the panel guessed the currency from the address. Prices already kept are corrected when the app updates. A custom vendor's country can be set with **Edit**.
- **Daily exchange rate** (SGD/MYR): ExchangeRate-API's aggregated market rate, with the ECB and Bank Negara Malaysia as fallbacks. Every price shows its converted value (≈), and **Cheapest anywhere** compares both countries in the currency you choose (`display_currency`). New options: `fx`, `fx_hour`, `display_currency`.
- **Home inventory takes store URLs** for things you buy again and again: paste them in the row's form or with **Add store URLs**. The row then shows where it is cheapest now, and **Prices** opens every store's price.
- **Add product URL works for any shop:** an unknown shop becomes a custom vendor. **Check a product URL** is removed.
- **One layout for every section**, like the home inventory: a wide card, buttons in its header, figures, one table with row buttons, and a notice line.

## 0.2.0

- **Venus Beauty (Singapore)** is a built-in vendor, with search. It is read from the Magento price boxes on its search and product pages: price, the price before a promotion, and stock.
- **Several product URLs for one product.** **Add several URLs** (on the Product URLs card, or **Add product URLs** in an item's price view) takes one address per line from any shops, for example every shop's page for one Kirei Kirei hand soap. Each is matched to its vendor, or a custom vendor is created for a new shop. Each is read straight away, and the item's price view lists them cheapest first, with unit prices.
- **Enter a price by hand** on a product URL, for a shop the app cannot read (AEON answers automated clients with bot protection, and the app does not try to get past it). A price entered this way counts in the comparison until it is older than twice the parse interval. **Check now** still tries the page and keeps your price when the page cannot be read.
- **Search results that match the words you typed come first.** Shops tend to list their promotions first.
- **Notes keep their line breaks.**

## 0.1.0

First release.

- **Vendors:** Lotus's, Village Grocer (Bites), Jaya Grocer and AEON (myAEON2go) in Malaysia, and FairPrice, Cold Storage and Sheng Siong in Singapore. You can also add your own vendors.
- **How each vendor is read:** Shopify search JSON, Sheng Siong's DDP API, JSON-LD and Next.js page data, with OpenGraph as the last resort.
- **KPDN PriceCatcher import:** supermarkets and hypermarkets in the areas you choose. The monthly file is streamed and is skipped when it has not changed.
- **Tracking list:** add, edit and delete items, with a price matrix across all vendors and a 30-day chart.
- **Product URLs:** add, edit and delete them. Each shows whether it is valid, its last check, when its price last changed and its next check.
- **Custom URLs:** check any product URL on demand, then save it to track it.
- **Home inventory:** add, edit and delete rows, set a minimum quantity and an expiry date, and adjust quantities with ± buttons.
- **Cheapest to buy:** the cheapest vendor per item, a cheapest split, and the best single store. Unit prices are compared, and RM and S$ are never mixed.
- **Prices are parsed every 7 days** by default, spread over the week. A validity check runs once a day.
- **The postcodes are set in Configuration.** Price-drop and failure notifications go to your phones.
- **Requests:** robots.txt, per-host spacing, run budgets and Retry-After are all respected, and bot protection is reported as Blocked.
