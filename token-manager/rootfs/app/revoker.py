"""Revoke refresh tokens by editing Home Assistant's auth store while Core is stopped.

Home Assistant's API only lets a user delete their own tokens, so removing
another user's is done in the file: back it up, stop Core, drop the chosen
refresh tokens, start Core. Home Assistant rewrites the store on its own, so
the file is never edited while Core runs. If anything goes wrong after the
edit, the backup is put back and Core is started again.

This module is the only code that handles the full auth store, secrets
included. Nothing is logged or returned from it but counts and token ids.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Final

from auth_store import TOKEN_TYPES
from safefile import atomic_write
from supervisor import Supervisor, SupervisorError

if TYPE_CHECKING:
    from collections.abc import Callable, Collection


_LOGGER = logging.getLogger(__name__)

BACKUP_DIR = Path("/data/backups")
KEEP_BACKUPS: Final = 5
CORE_WAIT_SECONDS: Final = 300
CORE_POLL_SECONDS: Final = 5


class RevokeError(RuntimeError):
    """Raised when tokens could not be revoked (the message is safe to show)."""


@dataclass(frozen=True, slots=True)
class Outcome:
    """What a revoke run did."""

    removed: int
    missing: int  # ids that were already gone
    backup: Path


def remove_tokens(text: str, token_ids: Collection[str]) -> tuple[str, int]:
    """The auth store ``text`` without the given refresh tokens, and how many were removed.

    Only login sessions and long-lived tokens can be removed; a system token
    with a requested id is left alone. Everything else is kept as it was.
    """

    try:
        doc = json.loads(text)
    except ValueError:
        raise RevokeError("The auth store is not valid JSON; nothing was changed") from None
    data = doc.get("data") if isinstance(doc, dict) else None
    rows = data.get("refresh_tokens") if isinstance(data, dict) else None
    if not isinstance(data, dict) or not isinstance(rows, list):
        raise RevokeError("The auth store has no refresh token list; nothing was changed")
    wanted = set(token_ids)
    kept = [
        r for r in rows if not (isinstance(r, dict) and r.get("id") in wanted and r.get("token_type") in TOKEN_TYPES)
    ]
    removed = len(rows) - len(kept)
    if removed:
        data["refresh_tokens"] = kept
    return json.dumps(doc, indent=4, ensure_ascii=False) + "\n", removed


def _backup(path: Path, backup_dir: Path) -> Path:
    backup_dir.mkdir(parents=True, exist_ok=True)
    target = backup_dir / f"auth.{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}.json"
    atomic_write(target, path.read_bytes())
    old = sorted(backup_dir.glob("auth.*.json"))[:-KEEP_BACKUPS]
    for stale in old:
        stale.unlink(missing_ok=True)
    return target


def revoke(  # noqa: PLR0913 - collaborators are injected for tests
    supervisor: Supervisor,
    token_ids: Collection[str],
    *,
    auth_path: Path,
    backup_dir: Path = BACKUP_DIR,
    sleep: Callable[[float], None] = time.sleep,
    wait_seconds: float = CORE_WAIT_SECONDS,
) -> Outcome:
    """Revoke ``token_ids`` (one Core stop/start for all of them)."""

    if not token_ids:
        raise RevokeError("Nothing to revoke")
    try:
        original = auth_path.read_bytes()
        text = original.decode("utf-8")
        edited, removed = remove_tokens(text, token_ids)
    except OSError as err:
        raise RevokeError(f"Cannot read the auth store: {err.strerror}") from None
    except UnicodeDecodeError:
        raise RevokeError("The auth store is not valid text; nothing was changed") from None
    missing = len(set(token_ids)) - removed
    if not removed:
        raise RevokeError("Those tokens are already gone")
    try:
        backup = _backup(auth_path, backup_dir)
    except OSError as err:
        raise RevokeError(f"Cannot write a backup ({err.strerror}); nothing was changed") from None

    _LOGGER.info("Stopping Home Assistant Core to revoke %d token(s)", removed)
    try:
        supervisor.stop_core()
    except SupervisorError as err:
        _start_quietly(supervisor)
        raise RevokeError(f"Could not stop Home Assistant: {err}") from None
    try:
        atomic_write(auth_path, edited)
    except OSError as err:
        _start_quietly(supervisor)
        raise RevokeError(f"Could not write the auth store: {err.strerror}; nothing was changed") from None
    try:
        supervisor.start_core()
        _wait_for_core(supervisor, sleep, wait_seconds)
    except (SupervisorError, RevokeError):
        _LOGGER.exception("Home Assistant did not come back; restoring the auth store backup")
        _restore(supervisor, auth_path, original)
        raise RevokeError("Home Assistant did not start after the change; the auth store was restored") from None
    _LOGGER.info("Revoked %d token(s); backup kept at %s", removed, backup.name)
    return Outcome(removed=removed, missing=missing, backup=backup)


def _wait_for_core(supervisor: Supervisor, sleep: Callable[[float], None], wait_seconds: float) -> None:
    waited = 0.0
    while not supervisor.core_responds():
        if waited >= wait_seconds:
            raise RevokeError("Home Assistant did not answer in time")
        sleep(CORE_POLL_SECONDS)
        waited += CORE_POLL_SECONDS


def _start_quietly(supervisor: Supervisor) -> None:
    try:
        supervisor.start_core()
    except SupervisorError:
        _LOGGER.exception("Starting Home Assistant failed; start it from Settings > System")


def _restore(supervisor: Supervisor, auth_path: Path, original: bytes) -> None:
    try:
        supervisor.stop_core()
    except SupervisorError:
        _LOGGER.warning("Stopping Home Assistant before restoring failed; continuing")
    try:
        atomic_write(auth_path, original)
    except OSError:
        _LOGGER.exception("Restoring the auth store failed; a copy is in the backups folder")
    _start_quietly(supervisor)
