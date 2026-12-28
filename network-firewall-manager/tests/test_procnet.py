"""Parsing /proc/net and mapping sockets to processes."""

from __future__ import annotations

import datetime as dt
import ipaddress
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "rootfs" / "app"))

import flows
import procmap
import procnet
import services
from helpers import FakeSupervisor, hex4, line, make_proc

LISTEN_ALL = "00000000:1FFB"  # 0.0.0.0:8187
NONE = "00000000:0000"


class ProcNetTest(unittest.TestCase):
    def test_ipv4_address_is_decoded(self) -> None:
        ip, port = procnet.parse_address(hex4(192, 0, 2, 10, 8123))
        self.assertEqual((str(ip), port), ("192.0.2.10", 8123))

    def test_ipv6_and_mapped_addresses(self) -> None:
        loopback = "00000000000000000000000001000000:0050"
        self.assertEqual(procnet.parse_address(loopback), (ipaddress.ip_address("::1"), 80))
        mapped = "0000000000000000FFFF00000A02000C:01BB"
        ip, _ = procnet.parse_address(mapped)
        self.assertEqual(str(ip), "12.0.2.10")  # little-endian word: 0A02000C -> 12.0.2.10

    def test_bad_address_raises(self) -> None:
        with self.assertRaises(ValueError):
            procnet.parse_address("nonsense")

    def test_table_states_and_bad_lines(self) -> None:
        text = procnet.HEADER if hasattr(procnet, "HEADER") else "header\n"
        text += line(LISTEN_ALL, NONE, "0A", 1) + "\n"
        text += line(hex4(192, 0, 2, 10, 40000), hex4(8, 8, 8, 8, 443), "01", 2) + "\n"
        text += "garbage line\n"
        socks = procnet.parse_table(text, "tcp")
        self.assertEqual([s.state for s in socks], ["LISTEN", "ESTABLISHED"])
        self.assertEqual(socks[1].remote_port, 443)

    def test_udp_bound_socket_counts_as_listening(self) -> None:
        text = "header\n" + line(LISTEN_ALL, NONE, "07", 3) + "\n"
        self.assertEqual(procnet.parse_table(text, "udp")[0].state, "LISTEN")


class OwnersAndServicesTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def _proc(self) -> Path:
        return make_proc(
            self.root,
            [
                line(LISTEN_ALL, NONE, "0A", 1001),
                line(hex4(127, 0, 0, 1, 5000), NONE, "0A", 1002),
                line(hex4(192, 0, 2, 10, 8187), hex4(192, 0, 2, 77, 50000), "01", 1003),
                line(hex4(192, 0, 2, 10, 40000), hex4(8, 8, 8, 8, 443), "01", 1004),
                line(hex4(192, 0, 2, 10, 40001), hex4(192, 0, 2, 1, 53), "01", 1005),
            ],
            {1001: "example-daemon", 1004: "example-client"},
        )

    def test_listeners_exposure_and_service(self) -> None:
        proc = self._proc()
        socks = procnet.read_all(proc)
        listeners = services.build(socks, procmap.owners(proc), {("tcp", 8187): "Example App"})
        self.assertEqual([(x.port, x.exposure) for x in listeners], [(8187, "all"), (5000, "loopback")])
        self.assertEqual(listeners[0].service, "Example App")
        self.assertEqual(listeners[1].service, "Unknown")

    def test_app_ports_cover_published_ports_and_a_host_network_panel(self) -> None:
        self.assertEqual(
            services.app_ports(FakeSupervisor()), {("tcp", 1883): "Example App", ("tcp", 5580): "Example App"}
        )

    def test_connections_directions_and_destinations(self) -> None:
        proc = self._proc()
        socks = procnet.read_all(proc)
        owners = procmap.owners(proc)
        conns = flows.connections(socks, owners)
        self.assertEqual(sorted(c.direction for c in conns), ["inbound", "outbound", "outbound"])
        dests = flows.destinations(conns)
        self.assertEqual(dests[0].scope, "public")  # internet first
        self.assertEqual(str(dests[0].remote_ip), "8.8.8.8")
        self.assertEqual(dests[1].scope, "private")
        if owners:
            self.assertEqual(dests[0].process, "example-client")

    def test_seen_destinations_are_remembered_once(self) -> None:
        proc = self._proc()
        conns = flows.connections(procnet.read_all(proc), procmap.owners(proc))
        dests = flows.destinations(conns)
        seen: dict[str, object] = {}
        now = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)
        self.assertEqual(len(flows.record_seen(seen, dests, now)), 1)  # only the internet one is "new"
        self.assertEqual(flows.record_seen(seen, dests, now), [])
        self.assertEqual(len(seen), 2)

    def test_seen_is_capped(self) -> None:
        seen: dict[str, object] = {f"k{i}": {"last": str(i)} for i in range(flows.MAX_SEEN + 5)}
        dest = flows.Destination("p", "tcp", ipaddress.ip_address("9.9.9.9"), 443, "public", 1)
        flows.record_seen(seen, [dest], dt.datetime(2026, 1, 1, tzinfo=dt.UTC))
        self.assertEqual(len(seen), flows.MAX_SEEN)
        self.assertIn(dest.key, seen)


if __name__ == "__main__":
    unittest.main()
