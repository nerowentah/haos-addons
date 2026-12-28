"""Listening ports: who owns them, which service they are and how far they are reachable."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from procmap import Owner
from procnet import IP, Socket
from supervisor import Supervisor, SupervisorError

_LOGGER = logging.getLogger(__name__)

WELL_KNOWN: dict[int, str] = {
    22: "SSH",
    53: "DNS",
    80: "HTTP",
    111: "rpcbind (NFS)",
    123: "NTP",
    443: "HTTPS",
    546: "DHCPv6 client",
    1883: "MQTT",
    5353: "mDNS",
    8123: "Home Assistant",
    8883: "MQTT (TLS)",
    22222: "HAOS debug SSH",
    1900: "UPnP / SSDP",
    4357: "HA Observer",
    5355: "LLMNR (name lookup)",
    18554: "go2rtc (camera streams)",
    18555: "go2rtc (WebRTC)",
    5683: "CoAP",
    6053: "ESPHome API",
    21063: "HomeKit",
    21064: "HomeKit",
}
EXPOSURE_ORDER = {"all": 0, "lan": 1, "loopback": 2}
EXPOSURE_LABEL = {"all": "All interfaces", "lan": "One interface", "loopback": "This host only"}


@dataclass(frozen=True, slots=True)
class Listener:
    """A port something listens on (IPv4 and IPv6 of the same port and exposure are one row)."""

    proto: str
    port: int
    bind: str
    exposure: str  # all | lan | loopback
    process: str
    service: str
    container: str


def exposure(ip: IP) -> str:
    """``all`` for 0.0.0.0 / ::, ``loopback`` for 127.x / ::1, otherwise ``lan`` (one specific interface)."""

    if ip.is_unspecified:
        return "all"
    if ip.is_loopback:
        return "loopback"
    return "lan"


def app_ports(supervisor: Supervisor) -> dict[tuple[str, int], str]:
    """(proto, host port) -> the name of the running app behind it (empty when the Supervisor is away).

    The app list comes from ``/supervisor/info``: the default API role may call ``.../info`` but not ``/addons``.
    A host-network app's panel listens on the host too, on its ingress port.
    """

    mapping: dict[tuple[str, int], str] = {}
    try:
        rows = supervisor.api_get("/supervisor/info").get("addons")
    except SupervisorError as err:
        _LOGGER.debug("App list not available: %s", err)
        return mapping
    for entry in rows if isinstance(rows, list) else []:
        if not isinstance(entry, dict) or entry.get("state") != "started" or not entry.get("slug"):
            continue
        try:
            info = supervisor.api_get(f"/addons/{entry['slug']}/info")
        except SupervisorError:
            continue
        name = str(entry.get("name") or entry["slug"])
        ingress = info.get("ingress_port")
        if info.get("host_network") is True and info.get("ingress") is True and isinstance(ingress, int):
            mapping[("tcp", ingress)] = name
        ports = info.get("network")
        for key, host in ports.items() if isinstance(ports, dict) else ():
            proto = str(key).partition("/")[2]
            if isinstance(host, int) and not isinstance(host, bool) and proto in ("tcp", "udp"):
                mapping[(proto, host)] = name
    return mapping


def build(sockets: list[Socket], owners: dict[int, Owner], published: dict[tuple[str, int], str]) -> list[Listener]:
    """The listening sockets as rows, strongest exposure first."""

    grouped: dict[tuple[str, int, str], Listener] = {}
    binds: dict[tuple[str, int, str], set[str]] = {}
    for sock in sockets:
        if sock.state != "LISTEN":
            continue
        kind = exposure(sock.local_ip)
        key = (sock.proto, sock.local_port, kind)
        binds.setdefault(key, set()).add(str(sock.local_ip))
        if key in grouped:
            continue
        owner = owners.get(sock.inode)
        process = owner.name if owner else ""
        service = published.get((sock.proto, sock.local_port)) or WELL_KNOWN.get(sock.local_port) or process
        grouped[key] = Listener(
            sock.proto, sock.local_port, "", kind, process, service or "Unknown", owner.container if owner else ""
        )
    rows = [
        Listener(
            item.proto,
            item.port,
            ", ".join(sorted(binds[key])),
            item.exposure,
            item.process,
            item.service,
            item.container,
        )
        for key, item in grouped.items()
    ]
    return sorted(rows, key=lambda r: (EXPOSURE_ORDER[r.exposure], r.port, r.proto))


def by_service(listeners: list[Listener]) -> dict[str, list[Listener]]:
    """The listeners grouped under their service name."""

    groups: dict[str, list[Listener]] = {}
    for item in listeners:
        groups.setdefault(item.service, []).append(item)
    return dict(sorted(groups.items(), key=lambda kv: kv[0].lower()))
