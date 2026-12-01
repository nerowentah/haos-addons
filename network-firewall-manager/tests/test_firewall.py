"""Rules: what is refused, what is rendered, and the rollback."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "rootfs" / "app"))

import config
import firewall
from helpers import FakeNft

PROTECTED = config.BUILTIN_PROTECTED


def rule(direction: str = "in", proto: str = "tcp", port: int | None = 8080, net: str = "") -> firewall.Rule:
    return firewall.validate(direction, proto, port, net, PROTECTED)


class ValidateTest(unittest.TestCase):
    def test_protected_ports_are_refused(self) -> None:
        for port in (22, 53, 8123, 22222, 8099):
            with self.assertRaises(firewall.FirewallError, msg=str(port)):
                rule(port=port)

    def test_protected_networks_are_refused(self) -> None:
        for net in ("127.0.0.1", "172.30.32.2", "172.30.0.0/16", "::1", "fe80::1", "0.0.0.0/0", "169.254.1.1"):
            with self.assertRaises(firewall.FirewallError, msg=net):
                rule("out", "", None, net)

    def test_shape_is_checked(self) -> None:
        cases: list[tuple[str, str, int | None, str]] = [
            ("sideways", "tcp", 80, ""),
            ("in", "icmp", 80, ""),
            ("in", "tcp", 70000, ""),
            ("in", "tcp", None, "198.51.100.0/24"),  # incoming needs a port
            ("out", "", None, ""),
            ("out", "", 8080, ""),  # a port needs a protocol
            ("out", "", None, "not an address"),
        ]
        for args in cases:
            with self.assertRaises(firewall.FirewallError, msg=str(args)):
                firewall.validate(args[0], args[1], args[2], args[3], PROTECTED)

    def test_network_is_normalised(self) -> None:
        self.assertEqual(rule("out", "", None, "198.51.100.7/24").net, "198.51.100.0/24")

    def test_stored_rules_skip_protection_but_not_shape(self) -> None:
        good = rule().to_json()
        self.assertEqual(firewall.rule_from_json(good), rule())
        self.assertIsNone(firewall.rule_from_json({"direction": "in", "proto": "tcp", "port": 99999}))
        self.assertIsNone(firewall.rule_from_json("nope"))


class RenderTest(unittest.TestCase):
    def test_script_is_one_transaction_in_our_own_table(self) -> None:
        script = firewall.render([rule(), rule("out", "", None, "198.51.100.7")])
        lines = script.splitlines()
        self.assertEqual(lines[0], "add table inet nfm")
        self.assertEqual(lines[1], "flush table inet nfm")
        self.assertIn('add rule inet nfm prerouting tcp dport 8080 drop comment "nfm:in-tcp-8080-all"', lines)
        self.assertIn(
            'add rule inet nfm output ip daddr 198.51.100.7/32 drop comment "nfm:out-any-0-198.51.100.7_32"', lines
        )
        self.assertTrue(any(x.startswith("add rule inet nfm forward ip daddr") for x in lines))
        self.assertNotIn("delete", script)

    def test_source_network_and_ipv6(self) -> None:
        script = firewall.render([rule("in", "udp", 5000, "2001:db8::/32")])
        self.assertIn("ip6 saddr 2001:db8::/32 udp dport 5000 drop", script)


class FirewallTest(unittest.TestCase):
    def setUp(self) -> None:
        self.nft = FakeNft()
        self.now = 1000.0
        self.fw = firewall.Firewall([], 120, runner=self.nft, clock=lambda: self.now)

    def test_new_rule_is_applied_and_rolls_back(self) -> None:
        self.fw.add(rule())
        self.assertEqual(len(self.nft.calls), 1)
        self.assertTrue(self.fw.unconfirmed)
        self.assertEqual(self.fw.seconds_left(), 120)
        self.now += 119
        self.assertFalse(self.fw.tick())
        self.now += 2
        self.assertTrue(self.fw.tick())
        self.assertEqual(self.fw.active, [])
        self.assertNotIn("dport 8080", self.nft.calls[-1][1])
        self.assertFalse(self.fw.unconfirmed)

    def test_confirm_keeps_the_rule(self) -> None:
        self.fw.add(rule())
        self.fw.confirm()
        self.now += 1000
        self.assertFalse(self.fw.tick())
        self.assertEqual(len(self.fw.confirmed), 1)

    def test_failed_apply_leaves_nothing_behind(self) -> None:
        self.nft.fail = True
        with self.assertRaises(firewall.FirewallError):
            self.fw.add(rule())
        self.assertEqual(self.fw.active, [])
        self.assertFalse(self.fw.unconfirmed)

    def test_duplicates_and_removal(self) -> None:
        self.fw.add(rule())
        with self.assertRaises(firewall.FirewallError):
            self.fw.add(rule())
        self.fw.remove(rule().rule_id)
        self.assertEqual((self.fw.active, self.fw.confirmed), ([], []))
        with self.assertRaises(firewall.FirewallError):
            self.fw.remove("nope")

    def test_flush_and_table_removal(self) -> None:
        self.fw.add(rule())
        self.fw.flush()
        self.assertEqual(self.fw.active, [])
        self.fw.remove_table()
        self.assertEqual(self.nft.calls[-1][0], ["delete", "table", "inet", "nfm"])

    def test_confirmed_rules_come_back_after_a_restart(self) -> None:
        restarted = firewall.Firewall([rule()], 120, runner=self.nft, clock=lambda: self.now)
        restarted.apply()
        self.assertIn("dport 8080", self.nft.calls[-1][1])
        self.assertFalse(restarted.unconfirmed)


if __name__ == "__main__":
    unittest.main()
