#!/usr/bin/env python3
"""Home Assistant app: Grocery Price Tracker - grocery prices across MY and SG supermarkets, in SQLite."""

from __future__ import annotations

import contextlib
import copy
import datetime as dt
import logging
import os
import queue
import signal
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from types import FrameType

import fx
import net
import panel
import redact
from checker import Checker
from config import Config, ConfigError, apply_log_level, load_config, load_options
from db import Database, DatabaseError
from pricecatcher import PriceCatcher, PriceCatcherError
from store import Store
from structured import ProductData
from supervisor import (
    Supervisor,
    SupervisorError,
    effective_targets,
    load_supervisor_token,
    merge_discovered,
    merge_s6_environment,
)
from vendors import PRESETS, VendorError
from webui import (
    PanelArgs,
    PanelError,
    PanelRouter,
    PanelServer,
    SecretError,
    SecretRefs,
    SetupView,
    initial_options,
    wait_for_valid_config,
)

_LOGGER = logging.getLogger("grocery_price_tracker")

VERSION = os.environ.get("GROCERY_PRICE_TRACKER_VERSION", "dev")
LOOP_SECONDS = 5
OPTIONS_CHECK_SECONDS = 30
PHONE_CHECK_SECONDS = 300
DUE_CHECK_SECONDS = 600
STORE_SAVE_SECONDS = 60
SHOWN_PROBLEMS = 3
RESULT_KEEP_SECONDS = 600  # search results stay on the page this long
WEB_DIR = Path(__file__).resolve().parent / "web"
NOTIFICATION_ID = "grocery_price_tracker"
JOB_ERRORS = (
    net.NetError,
    fx.FxError,
    PriceCatcherError,
    DatabaseError,
    VendorError,
    SupervisorError,
    OSError,
    ValueError,
)


@dataclass(slots=True)
class SearchResult:
    query: str
    found: list[tuple[int, str, list[ProductData], str]]  # (vendor id, vendor name, products, error)
    at: float


class App:
    """Keeps the database, runs the checks on one worker thread and serves the panel."""

    def __init__(  # noqa: PLR0913 - the tests inject the seams
        self,
        config: Config,
        supervisor: Supervisor,
        store: Store,
        db: Database,
        raw_options: dict[str, object] | None = None,
        *,
        client: net.Polite | None = None,
        clock: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.UTC),
    ) -> None:
        self.config = config
        self.raw_options = raw_options or {}
        self.secrets = SecretRefs()
        self.supervisor = supervisor
        self.store = store
        self.db = db
        self.stopping = threading.Event()
        self.client = client or net.Polite(stop=self.stopping)
        self.clock = clock
        self.version = VERSION
        self.checker = Checker(
            db,
            self.client,
            parse_days=lambda: self.config.price_parse_days,
            postcode=lambda country: self.config.postcode(country),  # noqa: PLW0108 - the config is replaced
            notify_drop=self.notify_drop,
            clock=clock,
        )
        self.pricecatcher = PriceCatcher(db, self.client, today=lambda: self.clock().astimezone().date())
        self.discovered: list[str] = []
        self.lock = threading.RLock()
        self.options_lock = threading.Lock()
        self.pending: tuple[dict[str, object], Config] | None = None
        self.wake = threading.Event()
        self.jobs: queue.Queue[tuple[str, Callable[[], str | None]]] = queue.Queue()
        self.busy: str | None = None
        self.last_job: tuple[str, str] | None = None
        self.search_result: SearchResult | None = None
        self.selected_item: int | None = None
        self.selected_from = "items"  # the section that shows the selected item's prices
        self.next_options_check = time.monotonic() + OPTIONS_CHECK_SECONDS
        self.next_phone_check = 0.0
        self.next_due_check = time.monotonic() + 30
        db.seed_vendors(PRESETS)

    # -- options ------------------------------------------------------------------------
    def apply_config(self, raw: dict[str, object], config: Config) -> None:
        old = self.config
        self.config = config
        self.raw_options = raw
        if old.log_level != config.log_level:
            apply_log_level(config.log_level)
        if old.price_parse_days != config.price_parse_days:
            _LOGGER.info("Price parse interval is now %d days; spreading the next checks", config.price_parse_days)
            self.checker.reschedule()
        if old.db_location != config.db_location:
            _LOGGER.warning("The database location changes after a restart of the app")
        _LOGGER.info("Applied updated options")

    def update_options(self, mutate: Callable[[dict[str, object]], None]) -> None:
        """Change the saved options from the panel; applied on the next loop pass."""

        with self.options_lock:
            try:
                base = self.supervisor.fetch_options()
            except SupervisorError as err:
                raise PanelError("Home Assistant is not reachable; try again") from err
            raw = copy.deepcopy(base)
            mutate(raw)
            try:
                config = load_config(self.secrets.resolve_options(raw))
            except (ConfigError, SecretError) as err:
                raise PanelError(str(err)) from err
            try:
                self.supervisor.write_options(raw)
            except SupervisorError as err:
                raise PanelError("Home Assistant rejected the change; see the app log") from err
            self.pending = (raw, config)
        self.wake.set()

    def check_options(self) -> None:
        try:
            raw = self.supervisor.fetch_options()
        except SupervisorError:
            return
        if raw == self.raw_options:
            return
        try:
            config = load_config(self.secrets.resolve_options(raw))
        except (ConfigError, SecretError) as err:
            _LOGGER.error("Ignoring updated options until they are fixed: %s", err)  # noqa: TRY400 - no traceback needed
            self.raw_options = raw
            return
        self.apply_config(raw, config)

    # -- phones / notifications ------------------------------------------------------------------
    @property
    def phones(self) -> dict[str, object]:
        return self.store.section("phones")

    def refresh_phones(self) -> None:
        found = self.supervisor.discover_mobile_targets()
        if found is None:
            return
        with self.lock:
            merged = merge_discovered(self.phones, found)
            self.discovered = found
            if merged != self.phones:
                self.store.data["phones"] = merged
                self.store.dirty = True

    def set_phone(self, name: str, value: bool) -> None:
        with self.lock:
            if name not in self.discovered:
                raise PanelError("That phone is no longer linked to Home Assistant; reload the page")
            self.phones[name] = value
            self.store.dirty = True

    def _notify(self, title: str, message: str, suffix: str) -> None:
        targets = effective_targets(self.discovered, self.phones)
        self.supervisor.notify(targets, title, message, f"{NOTIFICATION_ID}{suffix}")

    def notify_drop(self, title: str, message: str) -> None:
        if self.config.notify_on_price_drop:
            self._notify(title, message, "_price_drop")

    def notify_failure(self, title: str, message: str) -> None:
        if self.config.notify_on_failure:
            self._notify(title, message, "_failure")

    # -- jobs (one worker thread: checks can take minutes) ---------------------------------------
    def enqueue(self, label: str, job: Callable[[], str | None]) -> None:
        if self.busy == label or any(label == queued for queued, _job in list(self.jobs.queue)):
            raise PanelError(f"{label} is already running")
        self.jobs.put((label, job))

    def _worker(self) -> None:
        while not self.stopping.is_set():
            try:
                label, job = self.jobs.get(timeout=1)
            except queue.Empty:
                continue
            self.run_job(label, job)

    def run_job(self, label: str, job: Callable[[], str | None]) -> None:
        self.busy = label
        try:
            message = job()
            if message:
                self.last_job = (message, "ok")
        except JOB_ERRORS as err:
            _LOGGER.error("%s: %s", label, err)  # noqa: TRY400 - the message says it all
            self.last_job = (f"{label}: {err}", "error")
        except Exception:
            _LOGGER.exception("%s failed", label)
            self.last_job = (f"{label} failed; see the app log", "error")
        finally:
            self.busy = None
            self.wake.set()

    # -- the jobs ----------------------------------------------------------------------------------
    def job_due(self) -> str | None:
        run = self.db.start_run("prices")
        try:
            checked, changed, failed = self.checker.run_due()
        except Exception as err:
            self.db.finish_run(run, ok=False, message=str(err))
            raise
        message = f"Checked {checked} product URLs: {changed} price changes, {failed} failed"
        self.db.finish_run(run, ok=failed == 0, checked=checked, changed=changed, errors=failed, message=message)
        if checked:
            _LOGGER.info("%s", message)
            return message
        return None

    def job_validity(self) -> str:
        run = self.db.start_run("validity")
        health = self.checker.validity()
        bad = [h for h in health.values() if h.status != "ok"]
        message = f"Validity check: {len(health) - len(bad)} of {len(health)} vendors readable"
        self.db.finish_run(run, ok=not bad, checked=len(health), errors=len(bad), message=message)
        self.store.data["validity_day"] = self.clock().astimezone().date().isoformat()
        self.store.dirty = True
        return message

    def job_pricecatcher(self) -> str:
        run = self.db.start_run("pricecatcher")
        try:
            result = self.pricecatcher.sync()
        except PriceCatcherError as err:
            self.db.finish_run(run, ok=False, message=str(err))
            self.notify_failure("PriceCatcher import failed", str(err))
            raise
        self.db.finish_run(run, ok=True, checked=result.rows, message=result.message)
        self.store.data["pricecatcher_day"] = self.clock().astimezone().date().isoformat()
        self.store.dirty = True
        cutoff = (self.clock() - dt.timedelta(days=self.config.history_days)).date().isoformat()
        self.db.prune_history(cutoff)
        return result.message

    def job_fx(self) -> str:
        run = self.db.start_run("fx")
        try:
            message = fx.update(self.db, self.client, self.clock().astimezone().date())
        except fx.FxError as err:
            self.db.finish_run(run, ok=False, message=str(err))
            raise
        self.db.finish_run(run, ok=True, checked=1, message=message)
        self.store.data["fx_day"] = self.clock().astimezone().date().isoformat()
        self.store.dirty = True
        return message

    @property
    def rates(self) -> fx.Rates | None:
        return fx.current(self.db)

    def job_search(self, query: str) -> str:
        found = [(v.id, v.name, products, error) for v, products, error in self.checker.search_all(query)]
        with self.lock:
            self.search_result = SearchResult(query, found, time.monotonic())
        total = sum(len(p) for _vid, _name, p, _err in found)
        return f"Search '{query}': {total} products from {len(found)} vendors"

    def job_add_urls(self, urls: list[str], item_id: int | None) -> str:
        added, read, duplicates, problems = self.checker.add_urls(urls, item_id)
        parts = [f"Added {added} product URL{'s' if added != 1 else ''}, {read} read"]
        if duplicates:
            parts.append(f"{duplicates} already tracked")
        if problems:
            shown = problems[:SHOWN_PROBLEMS]
            parts.append("not read: " + "; ".join(shown) + ("…" if len(problems) > len(shown) else ""))
        return ", ".join(parts)

    def job_check_offer(self, offer_id: int) -> str:
        offer = self.db.offer(offer_id)
        if offer is None:
            return "That product URL was deleted"
        vendor = self.db.vendor(offer.vendor_id)
        if vendor is None:
            return "That vendor was deleted"
        self.client.start_run(10)
        try:
            result = self.checker.check_offer(offer, vendor)
        finally:
            self.client.start_run(None)
        return f"{vendor.name}: {'price read' if result.ok else result.reason}"

    def job_probe(self, vendor_id: int) -> str:
        vendor = self.db.vendor(vendor_id)
        if vendor is None:
            return "That vendor was deleted"
        self.client.start_run(10)
        try:
            from vendors import adapter_for  # noqa: PLC0415 - keeps the test seam on Checker

            health = adapter_for(vendor).probe(self.client, vendor)
        finally:
            self.client.start_run(None)
        self.db.set_vendor_status(vendor.id, health.status, health.reason)
        return f"{vendor.name}: {health.status.replace('_', ' ')} - {health.reason}"

    # -- schedule ------------------------------------------------------------------------------------
    def _daily_due(self, key: str, hour: int) -> bool:
        local = self.clock().astimezone()
        return local.hour >= hour and self.store.data.get(key) != local.date().isoformat()

    def _try_enqueue(self, label: str, job: Callable[[], str | None]) -> None:
        with contextlib.suppress(PanelError):  # already queued
            self.enqueue(label, job)

    def _tick(self) -> None:
        with self.options_lock:
            pending, self.pending = self.pending, None
        if pending is not None:
            self.apply_config(*pending)
        now = time.monotonic()
        if now >= self.next_options_check:
            self.next_options_check = now + OPTIONS_CHECK_SECONDS
            self.check_options()
        if now >= self.next_phone_check:
            self.next_phone_check = now + PHONE_CHECK_SECONDS
            self.refresh_phones()
        if now >= self.next_due_check:
            self.next_due_check = now + DUE_CHECK_SECONDS
            self._try_enqueue("Price check", self.job_due)
        if self._daily_due("validity_day", self.config.validity_check_hour):
            self.store.data["validity_day"] = self.clock().astimezone().date().isoformat()
            self._try_enqueue("Validity check", self.job_validity)
        if self.config.pricecatcher and self._daily_due("pricecatcher_day", self.config.pricecatcher_hour):
            self.store.data["pricecatcher_day"] = self.clock().astimezone().date().isoformat()
            self._try_enqueue("PriceCatcher import", self.job_pricecatcher)
        if self.config.fx and self._daily_due("fx_day", 0 if self.db.latest_rate() is None else self.config.fx_hour):
            self.store.data["fx_day"] = self.clock().astimezone().date().isoformat()
            self._try_enqueue("Exchange rate", self.job_fx)
        with self.lock:
            if self.search_result and now - self.search_result.at > RESULT_KEEP_SECONDS:
                self.search_result = None

    def run(self) -> None:
        worker = threading.Thread(target=self._worker, daemon=True, name="jobs")
        worker.start()
        last_save = time.monotonic()
        try:
            while not self.stopping.is_set():
                self.wake.clear()
                self._tick()
                if time.monotonic() - last_save >= STORE_SAVE_SECONDS or self.store.dirty:
                    with self.lock:
                        self.store.save()
                    last_save = time.monotonic()
                self.wake.wait(LOOP_SECONDS)
        finally:
            self.store.save()
            self.db.checkpoint()
            _LOGGER.info("Stopped")

    # -- panel -------------------------------------------------------------------------------------------
    def panel_state(self) -> dict[str, object]:
        return panel.state(self)

    def panel_toggle(self, toggle_id: str, value: bool) -> None:
        panel.toggle(self, toggle_id, value)

    def panel_action(self, action_id: str, args: PanelArgs) -> str | None:
        return panel.action(self, action_id, args)

    def panel_options(self, source: str, query: str) -> list[dict[str, str]]:
        return panel.options(self, source, query)


SETUP_HELP = (
    "Open Settings → Apps → Grocery Price Tracker → Configuration, fix the option named above and save. "
    "This page picks up the change within 15 seconds; no restart needed."
)
SETUP_EXAMPLE = """# Everything is optional:
postcode_my: ""        # e.g. 50000 (5 digits)
postcode_sg: ""        # e.g. 018956 (6 digits)
price_parse_days: 7
db_location: data"""


def _load_config(
    supervisor: Supervisor, secrets: SecretRefs, router: PanelRouter, stop: threading.Event
) -> tuple[dict[str, object], Config] | None:
    raw_options = initial_options(load_options, supervisor.fetch_options, secrets)

    def validate(raw: dict[str, object]) -> Config:
        return load_config(secrets.resolve_options(raw))

    try:
        return raw_options, validate(raw_options)
    except (ConfigError, SecretError) as err:
        _LOGGER.error("Configuration problem: %s", err)  # noqa: TRY400 - no traceback needed
        view = SetupView("Grocery Price Tracker", str(err), SETUP_HELP, SETUP_EXAMPLE)
        router.target = view
        result = wait_for_valid_config(supervisor.fetch_options, validate, view, stop)
        if result is None:
            return None
        raw, config = result
        if not isinstance(config, Config):
            raise TypeError("the options were validated into something that is not a Config") from None
        _LOGGER.info("Configuration is valid now; starting")
        return raw, config


def main() -> None:
    merge_s6_environment()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
    redact.install()
    _LOGGER.info("Starting Grocery Price Tracker %s", VERSION)
    token = load_supervisor_token()
    if not token:
        _LOGGER.error("No supervisor token; cannot reach Home Assistant")
        raise SystemExit(1)
    supervisor = Supervisor(token)
    stop = threading.Event()
    router = PanelRouter()

    def _stop(signum: int, _frame: FrameType | None) -> None:
        _LOGGER.info("Received signal %d; shutting down", signum)
        stop.set()
        if isinstance(router.target, App):
            router.target.stopping.set()
            router.target.wake.set()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    server = PanelServer(WEB_DIR, router.get_state, router.on_toggle, router.on_action, on_options=router.on_options)
    server.start()
    try:
        secrets = SecretRefs()
        loaded = _load_config(supervisor, secrets, router, stop)
        if loaded is None:
            return
        raw_options, config = loaded
        apply_log_level(config.log_level)
        store = Store()
        store.load()
        db = Database(config.db_path)
        _LOGGER.info("Database: %s", config.db_path)
        app = App(config, supervisor, store, db, raw_options)
        app.secrets = secrets
        router.target = app
        if stop.is_set():
            return
        app.run()
    finally:
        server.stop()


if __name__ == "__main__":
    main()
