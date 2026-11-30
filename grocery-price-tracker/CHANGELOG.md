# Changelog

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
