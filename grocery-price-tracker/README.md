# Grocery Price Tracker

![Supports aarch64 Architecture](https://img.shields.io/badge/aarch64-yes-green.svg)
![Supports amd64 Architecture](https://img.shields.io/badge/amd64-yes-green.svg)

Compare **grocery prices across Malaysian and Singapore supermarkets** and see the cheapest store to buy from. The app keeps a tracking list, the product URLs of each vendor and your home inventory in a local SQLite database.

## Features

- **Nine vendors built in:** Lotus's, Village Grocer, Jaya Grocer and AEON (myAEON2go) in Malaysia, and FairPrice, Cold Storage, The Meat Club and Venus Beauty in Singapore (AEON cannot be read automatically; enter its prices by hand). You can add any other shop with a product page URL.
- **APIs and structured data, not page layouts.** The app reads Shopify's JSON, schema.org JSON-LD and Next.js page data, so a redesign rarely breaks it.
- **A spreadsheet-like price comparison on its own page:** sort by any column, switch stores with a dropdown, search, and see what is cheapest to buy at each store.
- **Cheapest to buy:** the cheapest vendor for each item, a cheapest split across stores, and the best single store with what it is missing. Prices are compared per pack size (unit price), per currency, and across both countries with the daily exchange rate.
- **Tracking list, product URLs and home inventory** in one panel, each with add, edit and delete. A product URL shows whether it is still valid and when its price last changed. An inventory row that runs low adds its item to the shopping list.
- **Many links per product:** paste every shop's URL for one product (one per line) and the app reads them all and lists them cheapest first.
- **Barcodes per product page:** read where the shop publishes one, or scanned in; items whose stores disagree (often Malaysian and Singaporean packs) are marked.
- **Grocy-style home inventory:** bought/use with quantities and best-before dates, barcodes (scan into the search box), a place filter, to-buy quantities, stock value at today's cheapest prices and a stock journal.
- **Home inventory with store links:** paste the store pages of something you buy again and again into its inventory row, and the row shows where it is cheapest now.
- **RM and S$ both ways:** a daily market exchange rate converts every price, and each store's prices are always in its own country's currency.
- **Enter a price by hand** for a shop that blocks automated reading, such as AEON.
- **Polite by design.** Prices are parsed every 7 days by default and spread over the week. The app obeys robots.txt, sends at most one request a minute to each shop and backs off when asked. A site that blocks automated access is shown as **Blocked**; the app never tries to get past it.

## Install

[![Add repository](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fnerowentah%2Fhaos-addons)

1. Add the repository above.
2. Install **Grocery Price Tracker**, set your postcode in **Configuration** and start the app.
3. Open **Grocery Prices** from the sidebar.

Full documentation is in the app's **Documentation** tab, or in [DOCS.md](DOCS.md). See the [changelog](CHANGELOG.md) for the release history.
