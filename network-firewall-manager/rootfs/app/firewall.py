"""Block rules for the host's firewall, in a table of their own (``inet nfm``): Docker's and Home Assistant's
rules are never touched.

Safety: a new rule is removed again after a timer unless it is confirmed, rules that would cut off Home
Assistant, SSH, DNS or the ingress are refused, and unconfirmed rules are not saved, so a restart also undoes them.
Nothing here runs ``nft`` unless the caller asks (the app only does so with ``enforce_rules`` on).
"""

from __future__ import annotations

import ipaddress
import logging
import subprocess
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass

_LOGGER = logging.getLogger(__name__)

TABLE = "nfm"
MAX_RULES = 100
PORT_MAX = 65535
IPV6 = 6
NFT_TIMEOUT = 10
# Never blocked, whatever the rule says: this host, link-local and the Home Assistant container network.
PROTECTED_NETWORKS = tuple(
    ipaddress.ip_network(n) for n in ("127.0.0.0/8", "::1/128", "169.254.0.0/16", "fe80::/10", "172.30.0.0/16")
)
type Network = ipaddress.IPv4Network | ipaddress.IPv6Network
type Runner = Callable[[list[str], str], tuple[int, str]]


class FirewallError(ValueError):
    """A rule that is refused or a firewall call that failed; the message is shown in the panel."""


@dataclass(frozen=True, slots=True)
class Rule:
    """Drop traffic. ``in``: connections arriving on ``port`` (from ``net`` when given).
    ``out``: traffic leaving towards ``net`` (and ``port`` when given)."""

    rule_id: str
    direction: str  # in | out
    proto: str  # tcp | udp | "" (any, outbound with an address only)
    port: int | None
    net: str  # CIDR text, or ""

    def label(self) -> str:
        what = f"{self.proto or 'any'}" + (f" port {self.port}" if self.port else "")
        if self.direction == "in":
            return f"Block incoming {what}" + (f" from {self.net}" if self.net else "")
        return f"Block outgoing {what}" + (f" to {self.net}" if self.net else "")

    def to_json(self) -> dict[str, object]:
        return {
            "id": self.rule_id,
            "direction": self.direction,
            "proto": self.proto,
            "port": self.port,
            "net": self.net,
        }


def rule_from_json(raw: object) -> Rule | None:
    """A stored rule, or None when it does not look right (the file is ours, but be careful anyway)."""

    if not isinstance(raw, dict):
        return None
    port = raw.get("port")
    try:
        return validate(
            str(raw.get("direction", "")),
            str(raw.get("proto", "")),
            port if isinstance(port, int) and not isinstance(port, bool) else None,
            str(raw.get("net", "")),
            frozenset(),
            rule_id=str(raw.get("id", "")),
            check_protected=False,
        )
    except FirewallError:
        return None


def validate(  # noqa: PLR0913 - the fields of a rule
    direction: str,
    proto: str,
    port: int | None,
    net: str,
    protected_ports: frozenset[int],
    *,
    rule_id: str = "",
    check_protected: bool = True,
) -> Rule:
    """A checked rule; raises FirewallError with a plain explanation when it is refused."""

    if direction not in ("in", "out"):
        raise FirewallError("Choose incoming or outgoing")
    if proto not in ("tcp", "udp", ""):
        raise FirewallError("The protocol must be tcp or udp")
    if port is not None and not 1 <= port <= PORT_MAX:
        raise FirewallError("The port must be from 1 to 65535")
    network: Network | None = None
    if net.strip():
        try:
            network = ipaddress.ip_network(net.strip(), strict=False)
        except ValueError as err:
            raise FirewallError(f"{net.strip()!r} is not an IP address or network") from err
    if port is None and network is None:
        raise FirewallError("Give a port, an address or both")
    if port is not None and not proto:
        raise FirewallError("A port needs a protocol (tcp or udp)")
    if direction == "in" and port is None:
        raise FirewallError("Blocking incoming traffic needs a port")
    if check_protected:
        if port in protected_ports:
            raise FirewallError(f"Port {port} is protected: blocking it could lock you out")
        if network is not None and any(
            network.version == p.version and network.overlaps(p) for p in PROTECTED_NETWORKS
        ):
            raise FirewallError("That address is protected (this host, link-local and the Home Assistant network)")
        if network is not None and network.prefixlen == 0:
            raise FirewallError("Blocking every address is refused")
    text = str(network) if network is not None else ""
    ident = rule_id or f"{direction}-{proto or 'any'}-{port or 0}-{text.replace('/', '_').replace(':', '-') or 'all'}"
    return Rule(ident, direction, proto, port, text)


def _match(rule: Rule) -> str:
    parts: list[str] = []
    if rule.net:
        family = "ip6" if ipaddress.ip_network(rule.net).version == IPV6 else "ip"
        parts.append(f"{family} {'saddr' if rule.direction == 'in' else 'daddr'} {rule.net}")
    if rule.port is not None:
        parts.append(f"{rule.proto} dport {rule.port}")
    elif rule.proto:
        parts.append(f"meta l4proto {rule.proto}")
    parts.append(f'drop comment "{TABLE}:{rule.rule_id[:40]}"')
    return " ".join(parts)


def render(rules: Iterable[Rule]) -> str:
    """The nft script that makes exactly these rules the table's content (applied in one transaction)."""

    lines = [
        f"add table inet {TABLE}",
        f"flush table inet {TABLE}",
        f"add chain inet {TABLE} prerouting {{ type filter hook prerouting priority -150; policy accept; }}",
        f"add chain inet {TABLE} forward {{ type filter hook forward priority -10; policy accept; }}",
        f"add chain inet {TABLE} output {{ type filter hook output priority -10; policy accept; }}",
    ]
    for rule in rules:
        if rule.direction == "in":
            lines.append(f"add rule inet {TABLE} prerouting {_match(rule)}")
        else:  # leaving the host itself, and traffic the host forwards for its containers
            lines.append(f"add rule inet {TABLE} output {_match(rule)}")
            lines.append(f"add rule inet {TABLE} forward {_match(rule)}")
    return "\n".join(lines) + "\n"


def run_nft(args: list[str], script: str) -> tuple[int, str]:
    """Run ``nft`` (an argument list, the script on stdin: never a shell)."""

    try:
        done = subprocess.run(  # noqa: S603 - fixed program, arguments are ours, script is built from validated fields
            ["nft", *args],  # noqa: S607 - nft comes from the image's PATH
            input=script,
            capture_output=True,
            text=True,
            timeout=NFT_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as err:
        return 127, str(err)
    return done.returncode, (done.stderr or done.stdout).strip()


class Firewall:
    """The rules in force (``active``) and the ones that survive a restart (``confirmed``)."""

    def __init__(
        self,
        confirmed: list[Rule],
        rollback_seconds: int,
        *,
        runner: Runner = run_nft,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.confirmed = list(confirmed)
        self.active = list(confirmed)
        self.rollback_seconds = rollback_seconds
        self.runner = runner
        self.clock = clock
        self.deadline: float | None = None
        self.applied = False

    @property
    def unconfirmed(self) -> bool:
        return self.deadline is not None

    def seconds_left(self) -> int:
        return max(int((self.deadline or 0) - self.clock()), 0) if self.deadline is not None else 0

    def apply(self) -> None:
        """Make the kernel match ``active``; raises FirewallError when ``nft`` refuses."""

        code, out = self.runner(["-f", "-"], render(self.active))
        if code != 0:
            _LOGGER.error("nft failed (%d): %s", code, out)
            raise FirewallError(f"The firewall refused the rules: {out[:200] or 'nft is not available'}")
        self.applied = True

    def add(self, rule: Rule) -> None:
        if any(r.rule_id == rule.rule_id for r in self.active):
            raise FirewallError("That rule exists already")
        if len(self.active) >= MAX_RULES:
            raise FirewallError(f"At most {MAX_RULES} rules")
        previous = list(self.active)
        self.active.append(rule)
        try:
            self.apply()
        except FirewallError:
            self.active = previous
            raise
        if self.deadline is None:
            self.deadline = self.clock() + self.rollback_seconds

    def remove(self, rule_id: str) -> None:
        """Removing a block only opens things up, so it needs no confirmation."""

        if not any(r.rule_id == rule_id for r in self.active):
            raise FirewallError("That rule is gone already")
        self.active = [r for r in self.active if r.rule_id != rule_id]
        self.confirmed = [r for r in self.confirmed if r.rule_id != rule_id]
        self.apply()

    def confirm(self) -> None:
        self.confirmed = list(self.active)
        self.deadline = None

    def flush(self) -> None:
        self.active, self.confirmed, self.deadline = [], [], None
        self.apply()

    def tick(self) -> bool:
        """Undo unconfirmed rules once the timer ran out; True when that happened."""

        if self.deadline is None or self.clock() < self.deadline:
            return False
        _LOGGER.warning("Rollback: removing %d unconfirmed rule(s)", len(self.active) - len(self.confirmed))
        self.active = list(self.confirmed)
        self.deadline = None
        self.apply()
        return True

    def remove_table(self) -> None:
        """Take the whole table out (enforcement switched off); a missing table is fine."""

        self.runner(["delete", "table", "inet", TABLE], "")
        self.applied = False
