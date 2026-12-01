"""Which process owns a socket: socket inode -> pid -> process name (needs ``host_pid``; best effort)."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from pathlib import Path

_LOGGER = logging.getLogger(__name__)

SOCKET_LINK = re.compile(r"^socket:\[(\d+)\]$")
CONTAINER_ID = re.compile(r"([0-9a-f]{64})")
MAX_PROCESSES = 4000


@dataclass(frozen=True, slots=True)
class Owner:
    """The process that holds a socket; ``container`` is the short container id ("" on the host itself)."""

    pid: int
    name: str
    container: str = ""


def _container(proc: Path, pid: str) -> str:
    try:
        text = (proc / pid / "cgroup").read_text(encoding="ascii", errors="replace")
    except OSError:
        return ""
    found = CONTAINER_ID.search(text)
    return found.group(1)[:12] if found else ""


def owners(proc: Path) -> dict[int, Owner]:
    """Socket inode -> owner, for every process we may look into (others are skipped silently)."""

    result: dict[int, Owner] = {}
    try:
        entries = [p.name for p in proc.iterdir() if p.name.isdigit()]
    except OSError as err:
        _LOGGER.debug("Cannot list processes: %s", err)
        return result
    for pid in entries[:MAX_PROCESSES]:
        fd_dir = proc / pid / "fd"
        try:
            links = [fd.readlink() for fd in fd_dir.iterdir()]
        except OSError:
            continue  # not allowed, or the process just ended
        inodes = [int(found.group(1)) for link in links if (found := SOCKET_LINK.match(str(link)))]
        if not inodes:
            continue
        try:
            name = (proc / pid / "comm").read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            continue
        owner = Owner(int(pid), name or "?", _container(proc, pid))
        for inode in inodes:
            result.setdefault(inode, owner)
    return result
