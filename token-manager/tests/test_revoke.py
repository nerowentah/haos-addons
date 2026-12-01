"""Tests for revoking tokens (auth store edit with a fake Supervisor) and the stale-session cleanup."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "rootfs" / "app"))

import auth_store
import config
import review
import revoker
import supervisor

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "auth.json"
NOW = datetime(2026, 11, 9, tzinfo=UTC)


def session(
    token_id: str, user: str, last_used: str | None, created: str = "2026-01-01T00:00:00+00:00"
) -> dict[str, Any]:
    return {
        "id": token_id, "user_id": user, "client_id": f"https://{token_id}.example/", "client_name": None,
        "client_icon": None, "token_type": "normal", "created_at": created, "access_token_expiration": 1800.0,
        "token": "PLACEHOLDER-SECRET", "jwt_key": "PLACEHOLDER-JWT", "last_used_at": last_used,
        "last_used_ip": "192.0.2.50", "expire_at": None, "credential_id": None, "version": "2026.11.0",
    }  # fmt: skip


def document() -> dict[str, Any]:
    doc: dict[str, Any] = json.loads(FIXTURE.read_text(encoding="utf-8"))
    doc["data"]["refresh_tokens"] += [
        session("s-old", "user-owner", "2026-06-01T00:00:00+00:00"),
        session("s-older", "user-owner", "2026-03-01T00:00:00+00:00"),
        session("s-only", "user-plain", "2026-01-02T00:00:00+00:00"),
    ]
    return doc


class FakeCore(supervisor.Supervisor):
    def __init__(self, *, fail_start_once: bool = False) -> None:
        super().__init__("token")
        self.calls: list[str] = []
        self.fail_start_once = fail_start_once
        self.up = True

    def stop_core(self) -> None:
        self.calls.append("stop")
        self.up = False

    def start_core(self) -> None:
        self.calls.append("start")
        if self.fail_start_once:
            self.fail_start_once = False
            raise supervisor.SupervisorError("boom")
        self.up = True

    def core_responds(self) -> bool:
        return self.up


class StaleSessionTest(unittest.TestCase):
    def test_stale_sessions_keep_each_users_latest(self) -> None:
        snapshot = auth_store.parse(json.dumps(document()))
        found = review.stale_sessions(snapshot, NOW, 90)
        self.assertEqual([k.key_id for k in found], ["s-older", "s-old"])  # oldest first; latest ones stay
        self.assertEqual(review.stale_sessions(snapshot, NOW, 0), [])
        self.assertEqual(review.stale_sessions(snapshot, NOW, 3650), [])

    def test_config_defaults_and_bounds(self) -> None:
        cfg = config.load_config({})
        self.assertEqual(
            (cfg.stale_session_days, cfg.auto_cleanup, cfg.allow_revoke, cfg.cleanup_hour), (0, False, False, 3)
        )
        cfg = config.load_config({"stale_session_days": 99999, "cleanup_hour": 40, "auto_cleanup": "yes"})
        self.assertEqual((cfg.stale_session_days, cfg.cleanup_hour, cfg.auto_cleanup), (3650, 23, False))


class RevokeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.auth = root / "auth"
        self.backups = root / "backups"
        self.auth.write_text(json.dumps(document(), indent=4), encoding="utf-8")

    def ids(self) -> set[str]:
        return {r["id"] for r in json.loads(self.auth.read_text(encoding="utf-8"))["data"]["refresh_tokens"]}

    def run_revoke(self, core: FakeCore, ids: list[str]) -> revoker.Outcome:
        return revoker.revoke(core, ids, auth_path=self.auth, backup_dir=self.backups, sleep=lambda _s: None)

    def test_removes_only_the_chosen_tokens(self) -> None:
        before = self.ids()
        core = FakeCore()
        outcome = self.run_revoke(core, ["s-old", "llat-test", "system-supervisor", "nope"])
        self.assertEqual(outcome.removed, 2)  # the system token and the unknown id are left alone
        self.assertEqual(outcome.missing, 2)
        self.assertEqual(self.ids(), before - {"s-old", "llat-test"})
        self.assertEqual(core.calls, ["stop", "start"])
        self.assertTrue(outcome.backup.exists())
        self.assertIn("PLACEHOLDER-SECRET-TOKEN-1", self.auth.read_text(encoding="utf-8"))  # secrets kept in the file

    def test_nothing_to_do_does_not_touch_core(self) -> None:
        core = FakeCore()
        with self.assertRaises(revoker.RevokeError):
            self.run_revoke(core, ["nope"])
        self.assertEqual(core.calls, [])

    def test_restores_the_backup_when_core_does_not_come_back(self) -> None:
        original = self.auth.read_bytes()
        core = FakeCore(fail_start_once=True)
        with self.assertRaises(revoker.RevokeError):
            self.run_revoke(core, ["s-old"])
        self.assertEqual(self.auth.read_bytes(), original)
        self.assertEqual(core.calls, ["stop", "start", "stop", "start"])

    def test_keeps_only_a_few_backups(self) -> None:
        for _ in range(7):
            revoker._backup(self.auth, self.backups)
            (self.backups / f"auth.0{len(list(self.backups.iterdir()))}.json").write_text("{}")
        revoker._backup(self.auth, self.backups)
        self.assertLessEqual(len(list(self.backups.glob("auth.*.json"))), revoker.KEEP_BACKUPS)

    def test_invalid_store_is_refused(self) -> None:
        self.auth.write_text("{not json", encoding="utf-8")
        with self.assertRaises(revoker.RevokeError):
            self.run_revoke(FakeCore(), ["s-old"])


if __name__ == "__main__":
    unittest.main()
