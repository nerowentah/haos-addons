"""The app: look-only by default, rules only with enforcement on, and a panel that works from a snapshot."""

from __future__ import annotations

import copy
import datetime as dt
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "rootfs" / "app"))

import config
import main
import store
import webui
from helpers import STORED, FakeNft, FakeSupervisor, hex4, line, make_proc

NOW = dt.datetime(2026, 1, 10, 12, 0, tzinfo=dt.UTC)
NONE = "00000000:0000"


class AppTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.proc = make_proc(
            self.dir / "proc",
            [
                line("00000000:1FFB", NONE, "0A", 1001),
                line(hex4(192, 0, 2, 10, 40000), hex4(8, 8, 8, 8, 443), "01", 1004),
            ],
            {1001: "example-daemon", 1004: "example-client"},
        )
        self.sup = FakeSupervisor()
        self.store = store.Store(self.dir / "state.json")
        self.nft = FakeNft()
        self.app = self._app(STORED)

    def _app(self, stored: dict[str, object]) -> main.App:
        self.sup.stored = copy.deepcopy(stored)
        secrets = webui.SecretRefs()
        raw = webui.initial_options(lambda: copy.deepcopy(stored), self.sup.fetch_options, secrets)
        app = main.App(
            config.load_config(secrets.resolve_options(raw)),
            self.sup,
            self.store,
            raw,
            proc=self.proc,
            clock=lambda: NOW,
            runner=self.nft,
        )
        app.secrets = secrets
        return app

    def _enforcing(self) -> main.App:
        return self._app({**STORED, "enforce_rules": True})

    def test_default_options_never_touch_the_firewall(self) -> None:
        self.app.refresh()
        self.assertFalse(self.app.config.enforce_rules)
        with self.assertRaises(webui.PanelError):
            self.app.panel_action("block.port", webui.PanelArgs({"proto": "tcp", "port": 8187}))
        self.assertEqual(self.nft.calls, [])

    def test_panel_state_lists_ports_and_destinations(self) -> None:
        self.app.refresh()
        state = self.app.panel_state()
        self.assertEqual([p["id"] for p in state["pages"]], ["overview", "ports", "traffic", "rules"])  # type: ignore[attr-defined]
        self.app.clock = lambda: NOW + dt.timedelta(seconds=20)
        self.assertEqual(self.app.panel_state(), state)  # nothing counts seconds: an unchanged panel is not sent again
        text = repr(state)
        self.assertIn("8.8.8.8", text)
        self.assertIn("8187", text)

    def test_panel_state_before_the_first_read(self) -> None:
        self.assertIn("Reading the host", repr(self.app.panel_state()))

    def test_block_confirm_and_rollback(self) -> None:
        app = self._enforcing()
        app.refresh()
        message = app.panel_action("block.port", webui.PanelArgs({"proto": "tcp", "port": 8187}))
        self.assertIn("confirm within 120 s", str(message))
        self.assertIn("tcp dport 8187 drop", self.nft.calls[-1][1])
        app.panel_action("rules.confirm", webui.PanelArgs({}))
        self.assertEqual(len(self.store.data["rules"]), 1)  # type: ignore[arg-type]
        app.panel_action("block.dest", webui.PanelArgs({"net": "8.8.8.8"}))
        self.assertEqual(len(app.firewall.active), 2)
        self.assertEqual(len(self.store.data["rules"]), 1)  # type: ignore[arg-type]  # the new one is not saved

    def test_protected_port_is_refused(self) -> None:
        app = self._enforcing()
        with self.assertRaises(webui.PanelError):
            app.panel_action("block.port", webui.PanelArgs({"proto": "tcp", "port": 8123}))
        self.assertEqual(self.nft.calls, [])

    def test_extra_protected_ports_come_from_options(self) -> None:
        app = self._app({**STORED, "enforce_rules": True, "protected_ports": [8187]})
        with self.assertRaises(webui.PanelError):
            app.panel_action("block.port", webui.PanelArgs({"proto": "tcp", "port": 8187}))

    def test_switching_enforcement_off_removes_the_table(self) -> None:
        app = self._enforcing()
        app.sync_enforcement()
        self.assertTrue(app.firewall.applied)
        app.apply_config({**STORED}, config.load_config(STORED))
        self.assertEqual(self.nft.calls[-1][0], ["delete", "table", "inet", "nfm"])

    def test_toggle_writes_the_option(self) -> None:
        self.app.panel_toggle("enforce_rules", True)
        self.assertTrue(self.sup.written[-1]["enforce_rules"])
        with self.assertRaises(webui.PanelError):
            self.app.panel_toggle("nope", True)

    def test_new_internet_destination_notifies_after_the_first_pass(self) -> None:
        app = self._app({**STORED, "notify_on_new_destination": True})
        app.refresh()
        self.assertEqual(self.sup.sent, [])
        self.proc = make_proc(
            self.dir / "proc2",
            [line(hex4(192, 0, 2, 10, 40002), hex4(9, 9, 9, 9, 443), "01", 1006)],
        )
        app.proc = self.proc
        app.refresh()
        self.assertEqual(len(self.sup.sent), 1)
        self.assertIn("9.9.9.9", self.sup.sent[0][1])

    def _saved(self) -> dict[str, object]:
        """What is on disk now ({} before the first save)."""

        saved = store.Store(self.store.path)
        saved.load()
        return saved.data

    def test_reading_the_host_does_not_write_until_the_save_is_due(self) -> None:
        self.app.refresh()
        self.app.save_state()
        self.app.proc = make_proc(
            self.dir / "proc2",
            [line(hex4(192, 0, 2, 10, 40002), hex4(9, 9, 9, 9, 443), "01", 1006)],
        )
        self.app.refresh()  # a new destination waits as well
        self.app.save_state()
        self.assertFalse(self.store.path.exists())

        self.app.next_seen_save = 0.0
        self.app.save_state()
        self.assertEqual(len(self._saved()["seen"]), 2)  # type: ignore[arg-type]

        with mock.patch.object(self.store, "save") as save:  # the timer starts again
            self.app.refresh()
            self.app.save_state()
        save.assert_not_called()

    def test_stopping_saves_the_destinations(self) -> None:
        self.app.refresh()
        self.app.stopping.set()
        self.app.run()
        self.assertEqual(len(self._saved()["seen"]), 1)  # type: ignore[arg-type]

    def test_a_confirmed_rule_is_saved_at_once_with_the_destinations(self) -> None:
        app = self._enforcing()
        app.refresh()
        app.panel_action("block.port", webui.PanelArgs({"proto": "tcp", "port": 8187}))
        app.panel_action("rules.confirm", webui.PanelArgs({}))
        app.save_state()
        saved = self._saved()
        self.assertEqual(len(saved["rules"]), 1)  # type: ignore[arg-type]
        self.assertEqual(len(saved["seen"]), 1)  # type: ignore[arg-type]
        self.assertFalse(app.seen_changed)

    def test_options_are_validated(self) -> None:
        for bad in (
            {"refresh_seconds": 1},
            {"enforce_rules": "yes"},
            {"protected_ports": [0]},
            {"rollback_seconds": 5},
        ):
            with self.assertRaises(config.ConfigError, msg=str(bad)):
                config.load_config({**STORED, **bad})
        self.assertIn(8187, config.load_config({"protected_ports": [8187]}).protected_ports)


if __name__ == "__main__":
    unittest.main()
