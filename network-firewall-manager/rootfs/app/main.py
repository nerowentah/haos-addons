#!/usr/bin/env python3
"""Home Assistant app: Network Firewall Manager - open ports, connections, services and outbound destinations."""

from __future__ import annotations

import copy
import datetime as dt
import logging
import os
import signal
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from types import FrameType

import firewall
import flows
import panel
import procmap
import procnet
import redact
import services
from config import Config, ConfigError, apply_log_level, load_config, load_options
from store import Store
from supervisor import Supervisor, SupervisorError, load_supervisor_token, merge_s6_environment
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

_LOGGER = logging.getLogger("network_firewall_manager")

VERSION = os.environ.get("NETWORK_FIREWALL_MANAGER_VERSION", "dev")
LOOP_SECONDS = 1
OPTIONS_CHECK_SECONDS = 30
APPS_CHECK_SECONDS = 300
SEEN_SAVE_SECONDS = 900  # destinations change on every read; each save rewrites and syncs the whole file
WEB_DIR = Path(__file__).resolve().parent / "web"
MAX_LISTED = 5  # destinations named in one notification
NOTIFICATION_ID = "network_firewall_manager"


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


@dataclass(frozen=True, slots=True)
class Snapshot:
    """Everything the panel shows, read on the loop thread (the panel never reads /proc itself)."""

    at: dt.datetime
    listeners: tuple[services.Listener, ...] = ()
    connections: tuple[flows.Connection, ...] = ()
    destinations: tuple[flows.Destination, ...] = ()
    process_info: bool = True
    names: dict[str, str] = field(default_factory=dict)


class App:
    """Reads the host's sockets, applies the block rules the user asks for and serves the panel."""

    def __init__(  # noqa: PLR0913 - the tests inject the seams
        self,
        config: Config,
        supervisor: Supervisor,
        store: Store,
        raw_options: dict[str, object] | None = None,
        *,
        proc: Path = procnet.PROC,
        clock: Callable[[], dt.datetime] = _now,
        runner: firewall.Runner = firewall.run_nft,
    ) -> None:
        self.config = config
        self.raw_options = raw_options or {}
        self.secrets = SecretRefs()
        self.supervisor = supervisor
        self.store = store
        self.proc = proc
        self.clock = clock
        self.version = VERSION
        self.lock = threading.RLock()
        self.options_lock = threading.Lock()
        self.pending: tuple[dict[str, object], Config] | None = None
        self.stopping = threading.Event()
        self.wake = threading.Event()
        self.snapshot: Snapshot | None = None
        self.published: dict[tuple[str, int], str] = {}
        self.resolver = flows.Resolver()
        self.last_message: tuple[str, str] | None = None
        self.firewall = firewall.Firewall(self._stored_rules(), config.rollback_seconds, runner=runner)
        self.next_refresh = 0.0
        self.next_apps = 0.0
        self.next_options_check = time.monotonic() + OPTIONS_CHECK_SECONDS
        self.first_pass = True
        self.seen_changed = False  # destinations not on disk yet
        self.next_seen_save = time.monotonic() + SEEN_SAVE_SECONDS

    # -- stored rules -----------------------------------------------------------------------
    def _stored_rules(self) -> list[firewall.Rule]:
        rows = self.store.data.get("rules")
        found = [firewall.rule_from_json(item) for item in (rows if isinstance(rows, list) else [])]
        return [rule for rule in found if rule is not None]

    def _save_rules(self) -> None:
        self.store.data["rules"] = [rule.to_json() for rule in self.firewall.confirmed]
        self.store.dirty = True

    # -- options ----------------------------------------------------------------------------
    def view_config(self) -> Config:
        pending = self.pending
        return pending[1] if pending else self.config

    def apply_config(self, raw: dict[str, object], config: Config) -> None:
        old = self.config
        self.config = config
        self.raw_options = raw
        self.firewall.rollback_seconds = config.rollback_seconds
        if old.log_level != config.log_level:
            apply_log_level(config.log_level)
        if config.enforce_rules != old.enforce_rules:
            self.sync_enforcement()
        _LOGGER.info("Applied updated options")

    def sync_enforcement(self) -> None:
        """Rules are in the kernel exactly while ``enforce_rules`` is on."""

        try:
            if self.config.enforce_rules:
                _LOGGER.info("Rule enforcement on: applying %d rule(s)", len(self.firewall.active))
                self.firewall.apply()
            elif self.firewall.applied:
                _LOGGER.info("Rule enforcement off: removing the firewall table")
                self.firewall.remove_table()
                self.firewall.active = list(self.firewall.confirmed)
                self.firewall.deadline = None
        except firewall.FirewallError as err:
            self.last_message = (str(err), "error")

    def update_options(self, mutate: Callable[[dict[str, object]], None]) -> None:
        """Change the saved options from the panel; applied on the next loop pass (any thread)."""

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
        self.pending = None

    # -- reading the host ---------------------------------------------------------------------
    def refresh(self) -> Snapshot:
        sockets = procnet.read_all(self.proc)
        owners = procmap.owners(self.proc)
        now = time.monotonic()
        if now >= self.next_apps:
            self.next_apps = now + APPS_CHECK_SECONDS
            self.published = services.app_ports(self.supervisor)
        listeners = services.build(sockets, owners, self.published)
        conns = flows.connections(sockets, owners)
        dests = flows.destinations(conns)
        names = {str(d.remote_ip): self.resolver.lookup(d.remote_ip) for d in dests} if self.config.resolve_dns else {}
        moment = self.clock()
        with self.lock:
            new = flows.record_seen(self.store.section("seen"), dests, moment)
            self.seen_changed = self.seen_changed or bool(dests)
            snap = Snapshot(moment, tuple(listeners), tuple(conns), tuple(dests), bool(owners), names)
            self.snapshot = snap
        if new and not self.first_pass and self.config.notify_on_new_destination:
            self._notify_new(new)
        self.first_pass = False
        return snap

    def _notify_new(self, new: list[flows.Destination]) -> None:
        shown = ", ".join(f"{d.process or 'unknown'} -> {d.remote_ip}:{d.remote_port}" for d in new[:MAX_LISTED])
        extra = f" (+{len(new) - MAX_LISTED} more)" if len(new) > MAX_LISTED else ""
        targets = self.supervisor.discover_mobile_targets() or []
        self.supervisor.notify(targets, "New internet destination", shown + extra, f"{NOTIFICATION_ID}_new")

    # -- panel input ----------------------------------------------------------------------------
    def panel_toggle(self, toggle_id: str, value: bool) -> None:
        if toggle_id in ("enforce_rules", "resolve_dns", "notify_on_new_destination"):
            self.update_options(lambda raw: raw.__setitem__(toggle_id, value))
            return
        raise PanelError("Unknown setting")

    def _require_enforcement(self) -> None:
        if not self.config.enforce_rules:
            raise PanelError("Switch on 'Enforce firewall rules' first; until then the app only looks")

    def _add_rule(self, direction: str, proto: str, port: int | None, net: str) -> str:
        self._require_enforcement()
        try:
            rule = firewall.validate(direction, proto, port, net, self.config.protected_ports)
            with self.lock:
                self.firewall.add(rule)
        except firewall.FirewallError as err:
            raise PanelError(str(err)) from err
        return f"{rule.label()}: confirm within {self.config.rollback_seconds} s or it is undone"

    def panel_action(self, action_id: str, args: PanelArgs) -> str | None:
        if action_id == "refresh":
            self.next_refresh = 0.0
            self.wake.set()
            return "Refreshing..."
        if action_id == "rule.add":
            number = args.number("port", minimum=1, maximum=65535, integer=True)
            return self._add_rule(
                args.choice("direction", ("in", "out")),
                args.choice("proto", ("tcp", "udp", ""), default=""),
                int(number) if number is not None else None,
                args.text("net", max_len=60),
            )
        if action_id == "block.port":
            number = args.number("port", minimum=1, maximum=65535, integer=True, required=True)
            return self._add_rule("in", args.choice("proto", ("tcp", "udp")), int(number or 0), "")
        if action_id == "block.dest":
            return self._add_rule("out", "", None, args.text("net", max_len=60, required=True))
        if action_id in ("rule.remove", "rules.confirm", "rules.flush"):
            return self._rule_change(action_id, args)
        raise PanelError("Unknown action")

    def _rule_change(self, action_id: str, args: PanelArgs) -> str:
        self._require_enforcement()
        try:
            with self.lock:
                if action_id == "rule.remove":
                    self.firewall.remove(args.text("id", max_len=80, required=True))
                    message = "Rule removed"
                elif action_id == "rules.flush":
                    self.firewall.flush()
                    message = "All rules removed"
                else:
                    self.firewall.confirm()
                    message = "Rules confirmed and saved"
                self._save_rules()
        except firewall.FirewallError as err:
            raise PanelError(str(err)) from err
        return message

    def panel_state(self) -> dict[str, object]:
        return panel.state(self)

    # -- loop -------------------------------------------------------------------------------------
    def _tick(self) -> None:
        now = time.monotonic()
        if now >= self.next_options_check:
            self.next_options_check = now + OPTIONS_CHECK_SECONDS
            self.check_options()
        pending = self.pending
        if pending is not None:
            self.pending = None
            self.apply_config(*pending)
        if now >= self.next_refresh:
            self.next_refresh = now + self.config.refresh_seconds
            try:
                self.refresh()
            except OSError:
                _LOGGER.exception("Cannot read the host's sockets")
        if self.config.enforce_rules:
            try:
                with self.lock:
                    if self.firewall.tick():
                        self.last_message = ("Unconfirmed rules were undone", "warn")
            except firewall.FirewallError as err:
                _LOGGER.error("Rollback failed: %s", err)  # noqa: TRY400 - the message says it all

    def save_state(self, *, final: bool = False) -> None:
        """Save changed rules at once, and the destinations at most every SEEN_SAVE_SECONDS (or when stopping)."""

        with self.lock:
            now = time.monotonic()
            if self.seen_changed and (final or now >= self.next_seen_save):
                self.store.dirty = True
            if self.store.dirty:
                self.store.save()  # writes the destinations too; stays dirty when the write fails
                self.seen_changed = False
                self.next_seen_save = now + SEEN_SAVE_SECONDS

    def run(self) -> None:
        if self.config.enforce_rules:
            self.sync_enforcement()
        try:
            while not self.stopping.is_set():
                self.wake.clear()
                self._tick()
                self.save_state()
                self.wake.wait(LOOP_SECONDS)
        finally:
            self.resolver.close()
            self.save_state(final=True)
            _LOGGER.info("Stopped")


SETUP_HELP = (
    "Open Settings → Apps → Network Firewall Manager → Configuration, fix the option named above and save. "
    "This page picks up the change within 15 seconds; no restart needed."
)
SETUP_EXAMPLE = """# Everything is optional. The firewall is never touched unless you switch this on:
enforce_rules: false
refresh_seconds: 5
rollback_seconds: 120
protected_ports: []"""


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
        view = SetupView("Network Firewall Manager", str(err), SETUP_HELP, SETUP_EXAMPLE)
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
    redact.install()  # registered secrets (the Supervisor token...) never reach the log
    _LOGGER.info("Starting Network Firewall Manager %s", VERSION)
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
    server = PanelServer(WEB_DIR, router.get_state, router.on_toggle, router.on_action)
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
        app = App(config, supervisor, store, raw_options)
        app.secrets = secrets
        router.target = app
        if stop.is_set():
            return
        app.run()
    finally:
        server.stop()


if __name__ == "__main__":
    main()
