"""Connections and outbound destinations, and a memory of every internet address seen."""

from __future__ import annotations

import datetime as dt
import ipaddress
import socket as _socket
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from procmap import Owner
from procnet import IP, Socket

MAX_SEEN = 500
MAX_PENDING_LOOKUPS = 50
RESOLVE_WORKERS = 4
ACTIVE_STATES = {"ESTABLISHED", "SYN_SENT", "SYN_RECV", "CLOSE_WAIT"}


@dataclass(frozen=True, slots=True)
class Connection:
    """An open connection; ``direction`` is inbound, outbound or local (both ends on this host)."""

    direction: str
    proto: str
    local: str
    remote_ip: IP
    remote_port: int
    state: str
    process: str
    scope: str  # loopback | private | public


@dataclass(frozen=True, slots=True)
class Destination:
    """Everything one process has open to one remote address and port."""

    process: str
    proto: str
    remote_ip: IP
    remote_port: int
    scope: str
    connections: int

    @property
    def key(self) -> str:
        return f"{self.remote_ip}|{self.remote_port}|{self.proto}|{self.process}"


def scope(ip: IP) -> str:
    """``loopback``, ``private`` (LAN, link-local, container networks) or ``public`` (the internet)."""

    if ip.is_loopback or ip.is_unspecified:
        return "loopback"
    return "public" if ip.is_global and not ip.is_multicast else "private"


def connections(sockets: list[Socket], owners: dict[int, Owner]) -> list[Connection]:
    """Open connections, each marked inbound when its local port is one we listen on."""

    listening = {(s.proto, s.local_port) for s in sockets if s.state == "LISTEN"}
    result: list[Connection] = []
    for sock in sockets:
        if sock.state not in ACTIVE_STATES or sock.remote_port == 0:
            continue
        reach = scope(sock.remote_ip)
        if reach == "loopback":
            direction = "local"
        elif (sock.proto, sock.local_port) in listening:
            direction = "inbound"
        else:
            direction = "outbound"
        owner = owners.get(sock.inode)
        result.append(
            Connection(
                direction,
                sock.proto,
                f"{sock.local_ip}:{sock.local_port}",
                sock.remote_ip,
                sock.remote_port,
                sock.state,
                owner.name if owner else "",
                reach,
            )
        )
    return result


def destinations(conns: list[Connection]) -> list[Destination]:
    """Outbound connections grouped by process and remote address, internet addresses first."""

    groups: dict[tuple[str, str, IP, int], int] = {}
    reach: dict[IP, str] = {}
    for conn in conns:
        if conn.direction != "outbound":
            continue
        key = (conn.process, conn.proto, conn.remote_ip, conn.remote_port)
        groups[key] = groups.get(key, 0) + 1
        reach[conn.remote_ip] = conn.scope
    rows = [Destination(p, proto, ip, port, reach[ip], n) for (p, proto, ip, port), n in groups.items()]
    return sorted(rows, key=lambda d: (d.scope != "public", str(d.remote_ip), d.remote_port))


def _last(entry: object) -> str:
    return str(entry.get("last", "")) if isinstance(entry, dict) else ""


def record_seen(seen: dict[str, object], dests: list[Destination], now: dt.datetime) -> list[Destination]:
    """Remember the destinations (first and last seen, how often); returns the internet ones never seen before."""

    stamp = now.isoformat(timespec="seconds")
    new: list[Destination] = []
    for dest in dests:
        entry = seen.get(dest.key)
        if isinstance(entry, dict):
            entry["last"] = stamp
            entry["count"] = int(entry.get("count", 0)) + 1
            continue
        seen[dest.key] = {"first": stamp, "last": stamp, "count": 1}
        if dest.scope == "public":
            new.append(dest)
    if len(seen) > MAX_SEEN:
        oldest = sorted(seen, key=lambda k: _last(seen[k]))
        for key in oldest[: len(seen) - MAX_SEEN]:
            del seen[key]
    return new


class Resolver:
    """Reverse DNS in the background: ``lookup`` answers from the cache and starts a lookup when it has none."""

    def __init__(self) -> None:
        self.cache: dict[str, str] = {}
        self.pending: set[str] = set()
        self.pool = ThreadPoolExecutor(max_workers=RESOLVE_WORKERS, thread_name_prefix="rdns")

    def lookup(self, ip: IP) -> str:
        name = str(ip)
        if name in self.cache:
            return self.cache[name]
        if name not in self.pending and len(self.pending) < MAX_PENDING_LOOKUPS:
            self.pending.add(name)
            self.pool.submit(self._resolve, name)
        return ""

    def _resolve(self, name: str) -> None:
        try:
            host = _socket.gethostbyaddr(name)[0]
        except (OSError, UnicodeError):
            host = ""
        self.cache[name] = host
        self.pending.discard(name)

    def close(self) -> None:
        self.pool.shutdown(wait=False, cancel_futures=True)


def parse_cidr(text: str) -> ipaddress.IPv4Network | ipaddress.IPv6Network:
    """An address or network as typed (``192.0.2.7`` or ``198.51.100.0/24``); raises ValueError."""

    return ipaddress.ip_network(text.strip(), strict=False)
