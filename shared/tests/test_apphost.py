"""Live options and phone switches: what every app inherits from apphost."""

from __future__ import annotations

import copy
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent / "stubs"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

import apphost
import config
import store
import supervisor
import webui


class _Supervisor(supervisor.Supervisor):
    """Answers from memory; ``down`` and ``rejects`` make it fail."""

    def __init__(self) -> None:
        super().__init__("placeholder-token")
        self.stored: dict[str, object] = {"name": "!secret example"}
        self.found: list[str] | None = ["mobile_app_example"]
        self.down = False
        self.rejects = False

    def fetch_options(self) -> dict[str, object]:
        if self.down:
            raise supervisor.SupervisorError("down")
        return copy.deepcopy(self.stored)

    def write_options(self, options: dict[str, object]) -> None:
        if self.rejects:
            raise supervisor.SupervisorError("rejected")
        self.stored = copy.deepcopy(options)

    def discover_mobile_targets(self) -> list[str] | None:
        return self.found


class _App(apphost.PhonesHost, apphost.OptionsHost):
    def __init__(self, folder: Path) -> None:
        self.supervisor = self.sup = _Supervisor()
        self.secrets = webui.SecretRefs()
        self.secrets.learn({"name": "!secret example"}, {"name": "resolved-value"})
        self.raw_options = self.sup.fetch_options()
        self.config = config.Config("resolved-value")
        self.options_lock = threading.Lock()
        self.phone_lock = self.options_lock
        self.pending = None
        self.wake = threading.Event()
        self.store = store.Store(folder / "state.json")
        self.discovered = []

    def apply_config(self, raw: dict[str, object], config: config.Config) -> None:
        self.raw_options, self.config = raw, config


class AppHostTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.app = _App(Path(tmp.name))

    # -- options ----------------------------------------------------------------
    def test_a_panel_change_is_saved_with_references_and_waits_for_the_loop(self) -> None:
        self.app.update_options(lambda raw: raw.__setitem__("extra", 1))
        self.assertEqual(self.app.sup.stored, {"name": "!secret example", "extra": 1})
        self.assertTrue(self.app.wake.is_set())
        self.assertIsNotNone(self.app.pending)
        self.assertEqual(self.app.view_config().name, "resolved-value")

    def test_the_panel_shows_a_pending_change(self) -> None:
        self.app.update_options(lambda raw: raw.__setitem__("name", "new"))
        self.assertEqual(self.app.config.name, "resolved-value")
        self.assertEqual(self.app.view_config().name, "new")

    def test_a_change_that_cannot_be_saved_is_refused(self) -> None:
        def rename(raw: dict[str, object]) -> None:
            raw["name"] = "new"

        with self.assertRaisesRegex(webui.PanelError, "name is required"):
            self.app.update_options(lambda raw: raw.__setitem__("name", ""))
        self.app.sup.rejects = True
        with self.assertRaisesRegex(webui.PanelError, "rejected"):
            self.app.update_options(rename)
        self.app.sup.down = True
        with self.assertRaisesRegex(webui.PanelError, "not reachable"):
            self.app.update_options(rename)
        self.assertIsNone(self.app.pending)
        self.assertEqual(self.app.sup.stored, {"name": "!secret example"})

    def test_options_are_prepared_before_the_change(self) -> None:
        order: list[str] = []
        with mock.patch.object(self.app, "prepare_options", side_effect=lambda _raw: order.append("prepare")):
            self.app.update_options(lambda _raw: order.append("change"))
        self.assertEqual(order, ["prepare", "change"])

    def test_configuration_edits_are_applied_once(self) -> None:
        self.assertFalse(self.app.check_options())
        self.app.sup.stored = {"name": "edited"}
        self.assertTrue(self.app.check_options())
        self.assertEqual(self.app.config.name, "edited")
        self.assertFalse(self.app.check_options())

    def test_invalid_edits_are_reported_once_and_ignored(self) -> None:
        self.app.sup.stored = {"name": ""}
        with self.assertLogs("apphost", "ERROR"):
            self.assertFalse(self.app.check_options())
        with self.assertNoLogs("apphost", "ERROR"):
            self.assertFalse(self.app.check_options())
        self.assertEqual(self.app.config.name, "resolved-value")

    def test_an_unreachable_supervisor_changes_nothing(self) -> None:
        self.app.sup.down = True
        self.assertFalse(self.app.check_options())

    # -- phones -----------------------------------------------------------------
    def test_phones_are_listed_and_switched(self) -> None:
        self.app.refresh_phones()
        self.assertEqual(self.app.phones, {"mobile_app_example": True})
        self.assertTrue(self.app.store.dirty)
        self.app.set_phone("mobile_app_example", False)
        self.app.sup.found = ["mobile_app_example", "mobile_app_tablet"]
        self.app.refresh_phones()
        self.assertEqual(self.app.phones, {"mobile_app_example": False, "mobile_app_tablet": True})

    def test_an_unchanged_list_does_not_write_or_log(self) -> None:
        self.app.refresh_phones()
        self.app.store.dirty = False
        with self.assertNoLogs("apphost", "INFO"):
            self.app.refresh_phones()
        self.assertFalse(self.app.store.dirty)

    def test_known_phones_are_kept_while_home_assistant_is_down(self) -> None:
        self.app.refresh_phones()
        self.app.sup.found = None
        self.app.refresh_phones()
        self.assertEqual(self.app.discovered, ["mobile_app_example"])

    def test_an_unlinked_phone_cannot_be_switched(self) -> None:
        with self.assertRaises(webui.PanelError):
            self.app.set_phone("mobile_app_gone", True)


if __name__ == "__main__":
    unittest.main()
