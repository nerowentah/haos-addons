"""Token names, the prefilled Cloudflare link and tunnel-token checks."""

from __future__ import annotations

import base64
import json
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

import cftoken


def _token(**fields: str) -> str:
    return base64.b64encode(json.dumps(fields).encode()).decode()


def test_name_is_cleaned_and_defaulted() -> None:
    assert cftoken.sanitize_name("  My <b>token</b>! ", "d") == "My btokenb"
    assert cftoken.sanitize_name("", "Default") == "Default"
    assert len(cftoken.sanitize_name("x" * 200, "d")) == cftoken.MAX_NAME_CHARS


def test_link_carries_name_and_only_the_certificate_permissions() -> None:
    url = cftoken.token_link("HA & Co", cftoken.CERTIFICATE_PERMISSIONS)
    query = parse_qs(urlsplit(url).query)
    assert query["name"] == ["HA & Co"]
    assert json.loads(query["permissionGroupKeys"][0]) == [
        {"key": "zone", "type": "read"},
        {"key": "dns", "type": "edit"},
        {"key": "ssl_and_certificates", "type": "edit"},
    ]
    assert url.startswith("https://dash.cloudflare.com/profile/api-tokens?")


def test_tunnel_token_accepts_token_or_install_command() -> None:
    token = _token(a="acct", t="tunnel", s="secret")
    assert cftoken.parse_tunnel_token(f" {token} ") == token
    assert cftoken.parse_tunnel_token(f"sudo cloudflared service install {token}") == token


@pytest.mark.parametrize("bad", ["", "nope", _token(a="x"), base64.b64encode(b"[1]").decode()])
def test_tunnel_token_rejects_junk(bad: str) -> None:
    with pytest.raises(ValueError, match="not a tunnel token"):
        cftoken.parse_tunnel_token(bad)
