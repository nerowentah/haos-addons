"""A Supervisor that answers from memory, a fake nft and a fake /proc (placeholder data only)."""

from __future__ import annotations

import copy
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "rootfs" / "app"))

import supervisor

STORED: dict[str, object] = {
    "enforce_rules": False,
    "refresh_seconds": 5,
    "rollback_seconds": 120,
    "resolve_dns": False,
    "notify_on_new_destination": False,
    "protected_ports": [],
    "log_level": "info",
}

HEADER = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"


def line(local: str, remote: str, state: str, inode: int) -> str:
    return (
        f"   0: {local} {remote} {state} 00000000:00000000 00:00000000 00000000     0        0 {inode} 1 0 100 0 0 10 0"
    )


def hex4(a: int, b: int, c: int, d: int, port: int) -> str:
    """An IPv4 socket address as /proc prints it (bytes reversed)."""

    return f"{d:02X}{c:02X}{b:02X}{a:02X}:{port:04X}"


def make_proc(root: Path, lines: list[str], owners: dict[int, str] | None = None) -> Path:
    """A /proc with net/tcp holding ``lines`` and one process per owner (socket inode -> process name)."""

    (root / "net").mkdir(parents=True, exist_ok=True)
    (root / "net" / "tcp").write_text(HEADER + "\n".join(lines) + "\n", encoding="ascii")
    for number, (inode, name) in enumerate((owners or {}).items(), start=100):
        pid = root / str(number)
        (pid / "fd").mkdir(parents=True, exist_ok=True)
        (pid / "comm").write_text(name + "\n", encoding="utf-8")
        link = pid / "fd" / "3"
        try:
            link.symlink_to(f"socket:[{inode}]")
        except OSError:  # no symlinks on this machine: the owner mapping is simply absent
            return root
    return root


class FakeSupervisor(supervisor.Supervisor):
    """Answers the calls the app makes and records the options written."""

    def __init__(self) -> None:
        super().__init__("placeholder-token")
        self.stored = copy.deepcopy(STORED)
        self.written: list[dict[str, object]] = []
        self.sent: list[tuple[str, str]] = []

    def _request(
        self,
        url: str,
        method: str = "GET",
        body: object | None = None,  # noqa: ARG002
        timeout: float = supervisor.HTTP_TIMEOUT,  # noqa: ARG002
    ) -> object:
        path = url.removeprefix(supervisor.SUPERVISOR_API)
        if (method, path) == ("GET", "/supervisor/info"):
            return {"data": {"addons": [{"slug": "example_app", "name": "Example App", "state": "started"}]}}
        if path == "/addons/example_app/info":
            return {
                "data": {
                    "network": {"1883/tcp": 1883, "5683/udp": None},
                    "host_network": True,
                    "ingress": True,
                    "ingress_port": 5580,
                }
            }
        raise supervisor.SupervisorError(f"HTTP 404 from {method} {path}")

    def fetch_options(self) -> dict[str, object]:
        return copy.deepcopy(self.stored)

    def write_options(self, options: dict[str, object]) -> None:
        self.written.append(copy.deepcopy(options))
        self.stored = copy.deepcopy(options)

    def discover_mobile_targets(self) -> list[str] | None:
        return ["mobile_app_example_phone"]

    def notify(self, targets: list[str], title: str, message: str, notification_id: str) -> None:  # noqa: ARG002
        self.sent.append((title, message))


class FakeNft:
    """Records every nft call; ``fail`` makes the next ones fail."""

    def __init__(self) -> None:
        self.calls: list[tuple[list[str], str]] = []
        self.fail = False

    def __call__(self, args: list[str], script: str) -> tuple[int, str]:
        self.calls.append((args, script))
        return (1, "Operation not permitted") if self.fail else (0, "")
