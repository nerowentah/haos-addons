"""What every app object does the same way: live options and the per-phone notification switches.

Edit this file in ``shared/app`` only, then run ``python tools/sync_shared.py``.

An app class inherits :class:`OptionsHost` (and :class:`PhonesHost` when it
sends notifications) and sets the attributes they declare in its ``__init__``.
"""

from __future__ import annotations

import copy
import logging
import threading
from collections.abc import Callable
from contextlib import AbstractContextManager

from config import Config, ConfigError, load_config
from store import Store
from supervisor import Supervisor, SupervisorError, effective_targets, merge_discovered
from webui import PanelError, SecretError, SecretRefs

_LOGGER = logging.getLogger(__name__)


class OptionsHost:
    """Options that change while the app runs: from its panel, or from the Configuration tab."""

    config: Config
    raw_options: dict[str, object]  # as stored: with ``!secret`` references, never their values
    secrets: SecretRefs
    supervisor: Supervisor
    options_lock: threading.Lock
    pending: tuple[dict[str, object], Config] | None  # saved, applied on the next loop pass
    wake: threading.Event

    def apply_config(self, raw: dict[str, object], config: Config) -> None:
        """Switch to the new options (loop thread); every app has its own."""

        raise NotImplementedError

    def prepare_options(self, raw: dict[str, object]) -> None:
        """Repair the stored options before a panel change is made to them (nothing to do by default)."""

    def view_config(self) -> Config:
        """Config the panel should show (a saved-but-not-yet-applied change wins)."""

        pending = self.pending
        return pending[1] if pending else self.config

    def update_options(self, mutate: Callable[[dict[str, object]], None]) -> None:
        """Change the saved options from the panel; applied on the next loop pass (any thread)."""

        with self.options_lock:
            try:
                base = self.supervisor.fetch_options()
            except SupervisorError as err:
                # Never fall back to the start-up copy: it holds resolved !secret values.
                raise PanelError("Home Assistant is not reachable; try again") from err
            raw = copy.deepcopy(base)
            self.prepare_options(raw)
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

    def check_options(self) -> bool:
        """Pick up edits made in the Configuration tab (polled); True when new options were applied."""

        try:
            raw = self.supervisor.fetch_options()
        except SupervisorError:
            return False
        if raw == self.raw_options:
            return False
        try:
            config = load_config(self.secrets.resolve_options(raw))
        except (ConfigError, SecretError) as err:
            _LOGGER.error("Ignoring updated options until they are fixed: %s", err)  # noqa: TRY400 - no traceback needed
            self.raw_options = raw
            return False
        self.apply_config(raw, config)
        return True


class PhonesHost:
    """The phones linked to Home Assistant, each with a notification switch kept in /data."""

    supervisor: Supervisor
    store: Store
    discovered: list[str]
    phone_lock: AbstractContextManager[object]  # the lock that guards the app's store

    @property
    def phones(self) -> dict[str, object]:
        """Per-phone switches (phone name -> notify)."""

        return self.store.section("phones")

    def refresh_phones(self) -> None:
        """Re-list the linked phones (new phones are notified by default)."""

        found = self.supervisor.discover_mobile_targets()
        if found is None:
            return
        with self.phone_lock:
            merged = merge_discovered(self.phones, found)
            changed = merged != self.phones or found != self.discovered
            self.discovered = found
            if merged != self.phones:
                self.store.data["phones"] = merged
                self.store.dirty = True
        if changed:
            targets = effective_targets(self.discovered, self.phones)
            _LOGGER.info("Notifications go to %d phone(s): %s", len(targets), ", ".join(targets) or "-")

    def set_phone(self, name: str, value: bool) -> None:
        """Panel switch for one phone (applies immediately)."""

        with self.phone_lock:
            if name not in self.discovered:
                raise PanelError("That phone is no longer linked to Home Assistant; reload the page")
            self.phones[name] = value
            self.store.dirty = True
