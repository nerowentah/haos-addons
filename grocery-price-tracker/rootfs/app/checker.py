"""Price checks: the 7-day schedule, daily validity checks, and checking a custom URL on demand.

* Every tracked offer is parsed again once per ``price_parse_days``; the next
  check is spread with jitter, so a weekly run never hits one host all at once.
* Once a day every enabled vendor is probed (robots.txt, its search or product
  pages) and offers whose last check failed are tried again: that is what the
  panel's *valid* column and the vendor badges show.
* Pasted product URLs (``add_urls``) are read straight away with the same
  robots.txt and spacing rules; a site that is not a vendor yet becomes a
  custom vendor.
* A price is always in the currency of its store's country (a page that claims
  another currency is not believed: shop systems often report their base one).
"""

from __future__ import annotations

import contextlib
import datetime as dt
import logging
import random
import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from urllib.parse import urlsplit

import net
import units
import vendors as vendors_mod
from db import CURRENCY, Database, DatabaseError, Offer, Vendor, VendorSpec
from structured import ParseError, ProductData

_LOGGER = logging.getLogger(__name__)

RUN_BUDGET = 120  # requests per scheduled run (robots.txt included)
RUN_LIMIT = 40  # offers per scheduled run; the rest stay due for the next one
RETRY_FAILED_HOURS = 24
BACK_OFF_AFTER = 2  # failures in a row after which the daily run no longer retries early
JITTER = 0.1  # +-10% of the interval
CUSTOM_KEY = re.compile(r"[^a-z0-9]+")

type Notify = Callable[[str, str], None]


def round_robin(offers: list[Offer]) -> list[Offer]:
    """One offer per host in turn (first-due order kept per host): the per-host wait overlaps other hosts."""

    by_host: dict[str, list[Offer]] = {}
    for offer in offers:
        by_host.setdefault(urlsplit(offer.url).hostname or "", []).append(offer)
    queues = list(by_host.values())
    out: list[Offer] = []
    for index in range(max((len(q) for q in queues), default=0)):
        out.extend(q[index] for q in queues if index < len(q))
    return out


@dataclass(frozen=True, slots=True)
class CheckResult:
    """What one check found (``product`` is None when it failed)."""

    status: str  # ok | blocked | gone | changed | down | rate_limited | budget
    reason: str
    product: ProductData | None = None
    unit_price: float | None = None
    unit_label: str = ""
    retry_after: float | None = None
    vendor_name: str = ""

    @property
    def ok(self) -> bool:
        return self.product is not None


def country_of_host(host: str) -> str:
    """MY or SG from a shop's address (``.my`` / ``.sg`` domains); "" when the address does not say."""

    host = host.lower().rstrip(".")
    for country in CURRENCY:
        if host.endswith("." + country.lower()):
            return country
    return ""


def iso(moment: dt.datetime) -> str:
    return moment.astimezone(dt.UTC).replace(microsecond=0).isoformat()


def next_check_after(now: dt.datetime, days: int, rng: random.Random) -> dt.datetime:
    """``days`` from now, +-10%: offers checked together drift apart instead of bunching up."""

    seconds = days * 86400
    return now + dt.timedelta(seconds=seconds * rng.uniform(1 - JITTER, 1 + JITTER))


def spread(offer_ids: list[int], days: int, now: dt.datetime, rng: random.Random) -> list[tuple[int, str]]:
    """Next checks for ``offer_ids`` spread evenly over the next ``days`` (each due once per period)."""

    if not offer_ids:
        return []
    step = days * 86400 / len(offer_ids)
    return [
        (oid, iso(now + dt.timedelta(seconds=step * index + rng.uniform(0, step))))
        for index, oid in enumerate(offer_ids)
    ]


def unit_for(product: ProductData) -> tuple[float | None, str]:
    """The unit price: the vendor's own when it states one, else from the pack size in the title / URL."""

    stated = units.parse_unit_price_text(product.unit_price_text)
    if stated is not None:
        return stated
    size = (
        units.parse_size(product.size_text)
        or units.parse_size(product.title)
        or units.parse_size(urlsplit(product.url).path.replace("-", " "))
    )
    computed = units.unit_price(product.price, size)
    return computed if computed is not None else (None, "")


def outcome(err: Exception) -> CheckResult:
    """A failed check, named after what went wrong."""

    if isinstance(err, net.RateLimited):
        return CheckResult("rate_limited", str(err), retry_after=err.retry_after)
    if isinstance(err, net.NetError):
        return CheckResult(err.kind, str(err))
    if isinstance(err, ParseError):
        return CheckResult("changed", f"{err} (the page may have changed)")
    if isinstance(err, vendors_mod.VendorError):
        return CheckResult("changed", str(err))
    return CheckResult("down", str(err))


class Checker:
    """Runs checks against the database (any thread; the client spaces the requests)."""

    def __init__(  # noqa: PLR0913 - the tests inject the seams
        self,
        db: Database,
        client: net.Polite,
        *,
        parse_days: Callable[[], int],
        postcode: Callable[[str], str] = lambda _country: "",
        notify_drop: Notify | None = None,
        clock: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.UTC),
        rng: random.Random | None = None,
        adapter_for: Callable[[Vendor], vendors_mod.Adapter] = vendors_mod.adapter_for,
    ) -> None:
        self.db = db
        self.client = client
        self.parse_days = parse_days
        self.postcode = postcode
        self.notify_drop = notify_drop
        self.clock = clock
        self.rng = rng or random.Random()  # noqa: S311 - scheduling jitter only
        self.adapter_for = adapter_for

    # -- one product ---------------------------------------------------------------------------------
    def read(self, vendor: Vendor, url: str) -> CheckResult:
        """Read one product URL through the vendor's adapter (never raises for a site's failure)."""

        try:
            product = self.adapter_for(vendor).fetch(self.client, vendor, url)
        except (net.NetError, ParseError, vendors_mod.VendorError, ValueError) as err:
            return replace(outcome(err), vendor_name=vendor.name)
        if not product.ok:
            return CheckResult("changed", "The page has no price any more", vendor_name=vendor.name)
        price, label = unit_for(product)
        currency = self._currency(vendor, url, product.currency)
        return CheckResult(
            "ok",
            f"Read with {product.method}",
            replace(product, currency=currency),
            price,
            label,
            vendor_name=vendor.name,
        )

    def read_with_retries(self, vendor: Vendor, url: str) -> CheckResult:
        """``read``, retried after the wait the store (or the vendor's rule) names, while it is short.

        A 429 or 503 waits its Retry-After when that is within the rule's in-run limit; a network error or 5xx
        waits the rule's ``down_wait`` once. Walls, missing pages and changed pages are never retried.
        """

        rule = vendors_mod.retry_rule(vendor)
        self.client.retry_defaults[urlsplit(vendor.base_url).hostname or ""] = rule.default_wait
        result = self.read(vendor, url)
        tried = 1
        for attempt in range(1, rule.tries):
            if result.status == "rate_limited" and result.retry_after is not None:
                wait = result.retry_after
                if wait > rule.max_in_run_wait:
                    break
            elif result.status == "down" and rule.down_wait > 0 and attempt == 1:
                wait = rule.down_wait
            else:
                break
            try:
                self.client.pause(wait + 1)
            except net.NetError:
                break
            result = self.read(vendor, url)
            tried = attempt + 1
        if tried > 1 and not result.ok:
            result = replace(result, reason=f"{result.reason} (read {tried} times in this run)")
        return result

    def _currency(self, vendor: Vendor, url: str, claimed: str) -> str:
        """The store's own currency. A custom shop on a .com address (no country in it) is the one case
        where the page's MYR/SGD is taken as the hint for which country it is in."""

        if not claimed or claimed == vendor.currency:
            return vendor.currency
        host = urlsplit(url).hostname or ""
        if not vendor.preset and vendor.id and not country_of_host(host) and claimed in CURRENCY.values():
            country = next(c for c, cur in CURRENCY.items() if cur == claimed)
            self.db.set_vendor_country(vendor.id, country)
            _LOGGER.info("%s sells in %s: it is now listed as a %s shop", vendor.name, claimed, country)
            return claimed
        _LOGGER.debug("%s says %s; using %s (the store's country)", url, claimed, vendor.currency)
        return vendor.currency

    def _retry_at(self, offer: Offer, result: CheckResult, now: dt.datetime) -> dt.datetime:
        """When to read a failed page again: later each time it fails in a row.

        A short wait the store names is used once, then a day, then the parse interval (a page that stays
        unreadable costs no more than a readable one).
        """

        asked = dt.timedelta(seconds=result.retry_after or 0)
        day = dt.timedelta(hours=RETRY_FAILED_HOURS)
        later = max(dt.timedelta(days=self.parse_days()), day)
        steps = [day, later]
        if result.status == "rate_limited" and asked:
            steps.insert(0, asked)
        return now + max(steps[min(offer.fails, len(steps) - 1)], asked)

    def _log_failure(self, offer: Offer, vendor: Vendor, result: CheckResult) -> None:
        item = None if offer.item_id is None else self.db.item(offer.item_id)
        _LOGGER.warning(
            "%s: %s not read (%s): %s", vendor.name, item.name if item else offer.url, result.status, result.reason
        )

    def check_offer(self, offer: Offer, vendor: Vendor) -> CheckResult:
        """Check one tracked offer and save what was found (nothing when the run has no requests left)."""

        result = self.read_with_retries(vendor, offer.url)
        if result.status == "budget":
            return result
        now = self.clock()
        if not result.ok:
            self._log_failure(offer, vendor, result)
        if offer.manual and not result.ok:
            # a hand-entered price stays as it is; only the reason of the failed read is shown
            self.db.record_check(
                offer.id,
                status="ok",
                reason=f"Price entered by hand ({result.reason[:200]})",
                valid=True,
                next_check="9999-12-31T00:00:00+00:00",
                at=iso(now),
            )
            return result
        if offer.manual:
            self.db.clear_manual(offer.id)
        if result.ok and result.product is not None:
            product = result.product
            next_at = next_check_after(now, self.parse_days(), self.rng)
            before = offer.price
            changed = self.db.record_check(
                offer.id,
                status="ok",
                reason=result.reason,
                valid=True,
                next_check=iso(next_at),
                title=product.title,
                price=product.price,
                regular_price=product.regular_price,
                currency=product.currency,
                size=product.size_text,
                unit_price=result.unit_price,
                unit_label=result.unit_label,
                in_stock=product.in_stock,
                external_id=product.external_id,
                method=product.method,
                at=iso(now),
                barcode=product.barcode,
            )
            if changed:
                self._maybe_notify(offer, vendor, before, product)
            return result
        self.db.record_check(
            offer.id,
            status=result.status,
            reason=result.reason,
            valid=result.status == "rate_limited" and bool(offer.valid),
            next_check=iso(self._retry_at(offer, result, now)),
            at=iso(now),
        )
        return result

    def _maybe_notify(self, offer: Offer, vendor: Vendor, before: float | None, product: ProductData) -> None:
        if self.notify_drop is None or offer.item_id is None or product.price is None:
            return
        item = self.db.item(offer.item_id)
        if item is None or item.target_price is None:
            return
        if product.price <= item.target_price and (before is None or before > item.target_price):
            symbol = {"MYR": "RM", "SGD": "S$"}.get(product.currency, product.currency)
            self.notify_drop(
                f"Price drop: {item.name}",
                f"{vendor.name}: {symbol} {product.price:.2f} (your target {symbol} {item.target_price:.2f})",
            )

    # -- scheduled runs ------------------------------------------------------------------------------
    def run_due(self, *, limit: int = RUN_LIMIT, budget: int = RUN_BUDGET) -> tuple[int, int, int]:
        """Check the offers that are due; (checked, changed, failed)."""

        self.client.start_run(budget)
        try:
            return self._check_all(self.db.due_offers(iso(self.clock()), limit))
        finally:
            self.client.start_run(None)

    def _check_all(self, offers: list[Offer]) -> tuple[int, int, int]:
        """Check ``offers``, hosts taking turns; a host that limits or blocks is left alone for the rest."""

        vendors = {v.id: v for v in self.db.vendors()}
        checked = changed = failed = 0
        skip_hosts: set[str] = set()
        for offer in round_robin(offers):
            vendor = vendors.get(offer.vendor_id)
            host = urlsplit(offer.url).hostname or ""
            if vendor is None or host in skip_hosts:
                continue
            before = offer.price
            result = self.check_offer(offer, vendor)
            if result.status == "budget":
                break
            checked += 1
            if result.status in {"rate_limited", "blocked"}:
                skip_hosts.add(host)  # the rest of this host waits; others go on
            if result.ok and result.product is not None:
                changed += int(result.product.price != before)
            else:
                failed += 1
        return checked, changed, failed

    def _worth_retrying(self, offer: Offer, now: str) -> bool:
        """A failed offer the daily run reads again: not one that keeps failing and is not due yet."""

        if offer.manual or offer.status in {"ok", "unchecked"}:
            return False
        return offer.fails < BACK_OFF_AFTER or offer.next_check is None or offer.next_check <= now

    def validity(self, *, budget: int = RUN_BUDGET) -> dict[int, vendors_mod.Health]:
        """Probe every enabled vendor, then retry offers whose last check failed with the requests left."""

        self.client.start_run(budget)
        health: dict[int, vendors_mod.Health] = {}
        try:
            for vendor in self.db.vendors():
                if not vendor.enabled:
                    continue
                found = self.adapter_for(vendor).probe(self.client, vendor)
                if found.status == "budget":
                    continue  # not looked at: the vendor keeps the status it had
                health[vendor.id] = found
                self.db.set_vendor_status(vendor.id, found.status, found.reason)
            now = iso(self.clock())
            self._check_all(
                [
                    offer
                    for offer in self.db.offers()
                    if offer.vendor_id in health
                    and health[offer.vendor_id].status == "ok"
                    and self._worth_retrying(offer, now)
                ]
            )
        finally:
            self.client.start_run(None)
        return health

    def reschedule(self) -> None:
        """Spread every offer's next check over one period (after the interval changed)."""

        offers = [o.id for o in self.db.offers()]
        self.db.reschedule_all(spread(offers, self.parse_days(), self.clock(), self.rng))

    # -- custom URLs -----------------------------------------------------------------------------------
    def vendor_for_url(self, url: str) -> Vendor | None:
        for vendor in self.db.vendors():
            if vendors_mod.host_matches(vendor, url):
                return vendor
        return None

    def transient_vendor(self, url: str) -> Vendor:
        """A not-yet-saved vendor for a site that is not in the list (product-page reader)."""

        host = (urlsplit(url).hostname or "").lower()
        country = country_of_host(host) or "MY"
        return Vendor(
            id=0,
            key="custom-" + CUSTOM_KEY.sub("-", host.removeprefix("www.")).strip("-"),
            name=host.removeprefix("www."),
            country=country,
            currency=CURRENCY[country],
            adapter=vendors_mod.detect_adapter(self.client, url),
            base_url=f"https://{host}",
            outlet="",
            postcode="",
            enabled=True,
            preset=False,
            status="unchecked",
            status_reason="",
            can_search=False,
            last_checked=None,
        )

    def vendor_for_new_url(self, url: str) -> Vendor:
        """The vendor a pasted URL belongs to; a new custom vendor for a site that is not in the list."""

        vendor = self.vendor_for_url(url)
        if vendor is not None:
            return vendor
        found = self.transient_vendor(url)
        vendor_id = self.db.add_vendor(VendorSpec(found.key, found.name, found.country, found.adapter, found.base_url))
        saved = self.db.vendor(vendor_id)
        if saved is None:
            raise DatabaseError("The new vendor could not be saved")
        return saved

    def add_urls(self, urls: list[str], item_id: int | None) -> tuple[int, int, int, list[str]]:
        """Track several product URLs for one item and read each now; (added, read, duplicates, problems)."""

        added = read = duplicates = 0
        problems: list[str] = []
        known = {o.url for o in self.db.offers()}
        for url in map(vendors_mod.clean_url, urls):
            if url in known:
                duplicates += 1
                continue
            self.client.start_run(12)
            try:
                vendor = self.vendor_for_new_url(url)
                offer_id = self.db.add_offer(vendor.id, url, item_id=item_id)
                offer = self.db.offer(offer_id)
                if offer is None:
                    continue
                added += 1
                known.add(url)
                result = self.check_offer(offer, vendor)
                if result.ok:
                    read += 1
                else:
                    problems.append(f"{vendor.name}: {result.reason[:120]}")
            except (DatabaseError, net.NetError) as err:
                problems.append(f"{url[:60]}: {err}")
            finally:
                self.client.start_run(None)
        return added, read, duplicates, problems

    def search_all(self, query: str, *, per_vendor_budget: int = 6) -> list[tuple[Vendor, list[ProductData], str]]:
        """Search every enabled vendor that can; (vendor, results, error) per vendor."""

        out: list[tuple[Vendor, list[ProductData], str]] = []
        searchable = [v for v in self.db.vendors() if v.enabled and v.can_search]
        for vendor in searchable:  # every robots.txt first: the searches then wait out one gap together
            with contextlib.suppress(net.NetError, ValueError):  # the search below reports it
                self.client.allowed(vendor.base_url)
        for vendor in searchable:
            self.client.start_run(per_vendor_budget)
            try:
                found = self.adapter_for(vendor).search(self.client, vendor, query)
                out.append((vendor, found, ""))
            except (net.NetError, ParseError, vendors_mod.VendorError, ValueError) as err:
                out.append((vendor, [], str(err)))
            finally:
                self.client.start_run(None)
        return out
