"""Token names, the prefilled Cloudflare link and tunnel-token checks."""

from __future__ import annotations

import base64
import json
import sys
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

import cftoken


def _token(**fields: str) -> str:
    return base64.b64encode(json.dumps(fields).encode()).decode()


class CfTokenTest(unittest.TestCase):
    def test_name_is_cleaned_and_defaulted(self) -> None:
        self.assertEqual(cftoken.sanitize_name("  My <b>token</b>! ", "d"), "My btokenb")
        self.assertEqual(cftoken.sanitize_name("", "Default"), "Default")
        self.assertEqual(len(cftoken.sanitize_name("x" * 200, "d")), cftoken.MAX_NAME_CHARS)

    def test_link_carries_name_and_only_the_certificate_permissions(self) -> None:
        url = cftoken.token_link("HA & Co", cftoken.CERTIFICATE_PERMISSIONS)
        query = parse_qs(urlsplit(url).query)
        self.assertEqual(query["name"], ["HA & Co"])
        self.assertEqual(
            json.loads(query["permissionGroupKeys"][0]),
            [
                {"key": "zone", "type": "read"},
                {"key": "dns", "type": "edit"},
                {"key": "ssl_and_certificates", "type": "edit"},
            ],
        )
        self.assertTrue(url.startswith("https://dash.cloudflare.com/profile/api-tokens?"))

    def test_tunnel_token_accepts_token_or_install_command(self) -> None:
        token = _token(a="acct", t="tunnel", s="secret")
        self.assertEqual(cftoken.parse_tunnel_token(f" {token} "), token)
        self.assertEqual(cftoken.parse_tunnel_token(f"sudo cloudflared service install {token}"), token)

    def test_tunnel_token_rejects_junk(self) -> None:
        for bad in ("", "nope", _token(a="x"), base64.b64encode(b"[1]").decode()):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "not a tunnel token"):
                cftoken.parse_tunnel_token(bad)


if __name__ == "__main__":
    unittest.main()
