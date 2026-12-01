"""Read the host's sockets from /proc/net (tcp, tcp6, udp, udp6). Pure parsing; no shelling out."""

from __future__ import annotations

import ipaddress
import logging
from dataclasses import dataclass
from pathlib import Path

_LOGGER = logging.getLogger(__name__)

PROC = Path("/proc")
TABLES: tuple[tuple[str, str, bool], ...] = (
    ("tcp", "tcp", False),
    ("tcp6", "tcp", True),
    ("udp", "udp", False),
    ("udp6", "udp", True),
)
IPV4_HEX, IPV6_HEX, FIELDS_MIN = 8, 32, 10
IPV4_BYTES = 4
TCP_STATES = {
    "01": "ESTABLISHED",
    "02": "SYN_SENT",
    "03": "SYN_RECV",
    "04": "FIN_WAIT1",
    "05": "FIN_WAIT2",
    "06": "TIME_WAIT",
    "07": "CLOSE",
    "08": "CLOSE_WAIT",
    "09": "LAST_ACK",
    "0A": "LISTEN",
    "0B": "CLOSING",
}
type IP = ipaddress.IPv4Address | ipaddress.IPv6Address


@dataclass(frozen=True, slots=True)
class Socket:
    """One socket: ``state`` is LISTEN for a bound-but-unconnected UDP socket too."""

    proto: str
    local_ip: IP
    local_port: int
    remote_ip: IP
    remote_port: int
    state: str
    inode: int
    uid: int


def parse_address(text: str) -> tuple[IP, int]:
    """``0100007F:0050`` (IPv4) or a 32-hex-digit IPv6 address, with its port. Raises ValueError."""

    host, _, port = text.partition(":")
    if len(host) not in (IPV4_HEX, IPV6_HEX) or not port:
        raise ValueError(f"not a socket address: {text!r}")
    raw = bytes.fromhex(host)
    # /proc prints each 32-bit word in the machine's (little-endian) byte order.
    packed = b"".join(raw[i : i + 4][::-1] for i in range(0, len(raw), 4))
    ip: IP = ipaddress.IPv4Address(packed) if len(packed) == IPV4_BYTES else ipaddress.IPv6Address(packed)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip, int(port, 16)


def parse_table(text: str, proto: str) -> list[Socket]:
    """The sockets of one /proc/net file; lines that do not parse are skipped."""

    sockets: list[Socket] = []
    for line in text.splitlines()[1:]:
        fields = line.split()
        if len(fields) < FIELDS_MIN:
            continue
        try:
            local_ip, local_port = parse_address(fields[1])
            remote_ip, remote_port = parse_address(fields[2])
            code = fields[3].upper()
            inode, uid = int(fields[9]), int(fields[7])
        except ValueError:
            continue
        udp_state = "LISTEN" if remote_port == 0 else "ESTABLISHED"
        state = TCP_STATES.get(code, code) if proto == "tcp" else udp_state
        sockets.append(Socket(proto, local_ip, local_port, remote_ip, remote_port, state, inode, uid))
    return sockets


def read_all(proc: Path = PROC) -> list[Socket]:
    """Every socket of the network namespace /proc belongs to (the host's, with ``host_network``)."""

    sockets: list[Socket] = []
    for name, proto, _v6 in TABLES:
        try:
            text = (proc / "net" / name).read_text(encoding="ascii")
        except OSError as err:
            _LOGGER.debug("Cannot read /proc/net/%s: %s", name, err)
            continue
        sockets.extend(parse_table(text, proto))
    return sockets
