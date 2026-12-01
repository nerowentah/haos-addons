"""The app options."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "rootfs" / "app"))

import config


class ConfigTest(unittest.TestCase):
    def test_defaults(self) -> None:
        parsed = config.load_config({})
        self.assertEqual((parsed.price_parse_days, parsed.db_path), (7, config.DATA_DB))
        self.assertEqual(parsed.postcode("MY"), "")

    def test_postcodes_and_location(self) -> None:
        parsed = config.load_config({"postcode_my": "50000", "postcode_sg": "018956", "db_location": "share"})
        self.assertEqual(
            (parsed.postcode("MY"), parsed.postcode("SG"), parsed.db_path), ("50000", "018956", config.SHARE_DB)
        )

    def test_bad_values_are_errors(self) -> None:
        bad: tuple[dict[str, object], ...] = (
            {"postcode_my": "5000"},
            {"postcode_sg": "12345"},
            {"price_parse_days": 0},
            {"price_parse_days": True},
            {"db_location": "media"},
        )
        for raw in bad:
            with self.subTest(raw=raw), self.assertRaises(config.ConfigError):
                config.load_config(raw)

    def test_removed_options_are_ignored(self) -> None:
        self.assertEqual(config.load_config({"pricecatcher": "yes"}), config.load_config({}))


if __name__ == "__main__":
    unittest.main()
