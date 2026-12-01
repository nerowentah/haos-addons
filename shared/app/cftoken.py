"""Least-privilege Cloudflare tokens: a name, a prefilled "Create Custom Token" link, tunnel-token checks.

The app never creates a token itself and never asks for a powerful one. The panel asks for a
name, then opens Cloudflare's token page with the name and ONLY the permissions the app needs
already chosen. Cloudflare's page cannot pin a zone from a link, so the person picks the one
zone (or the one account) there; the panel text says so.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
from typing import Final
from urllib.parse import quote

TOKEN_PAGE: Final = "https://dash.cloudflare.com/profile/api-tokens"  # noqa: S105 - a web page, not a secret
ZERO_TRUST_TUNNELS: Final = "https://one.dash.cloudflare.com/?to=/:account/networks/tunnels"
MAX_NAME_CHARS: Final = 60
_NAME_BAD = re.compile(r"[^A-Za-z0-9 ._-]+")

type Permission = tuple[str, str]  # (Cloudflare permission key, read | edit)

# Zone-scoped: choose "Specific zone" on the Cloudflare page.
CERTIFICATE_PERMISSIONS: Final[tuple[Permission, ...]] = (
    ("zone", "read"),
    ("dns", "edit"),  # Let's Encrypt places a TXT record while it checks
    ("ssl_and_certificates", "edit"),  # Cloudflare Origin certificates
)


def sanitize_name(raw: object, default: str) -> str:
    """A token name Cloudflare accepts: letters, digits, space . _ - ; at most 60 characters."""

    text = _NAME_BAD.sub("", str(raw or "")).strip()[:MAX_NAME_CHARS].strip()
    return text or default


def token_link(name: str, permissions: tuple[Permission, ...]) -> str:
    """The https link that opens Cloudflare's Create Custom Token page with ``name`` and ``permissions`` set."""

    keys = json.dumps([{"key": key, "type": kind} for key, kind in permissions], separators=(",", ":"))
    return (
        f"{TOKEN_PAGE}?permissionGroupKeys={quote(keys, safe='')}&accountId=%2A&zoneId=all&name={quote(name, safe='')}"
    )


def parse_tunnel_token(raw: object) -> str:
    """A Zero Trust tunnel token (``eyJhIjoi...``) as pasted; ValueError when it is not one.

    It is base64 JSON holding the account tag (``a``), tunnel id (``t``) and secret (``s``). It only
    lets a connector run that one tunnel: no API access, so no scope to limit.
    """

    text = str(raw or "").strip()
    if text.lower().startswith("sudo ") or " " in text:  # the whole install command was pasted: take its token
        text = text.split()[-1]
    try:
        fields = json.loads(base64.b64decode(text + "=" * (-len(text) % 4), validate=True))
    except (binascii.Error, ValueError):
        fields = None
    if not isinstance(fields, dict) or not all(isinstance(fields.get(key), str) and fields[key] for key in "ats"):
        raise ValueError("That is not a tunnel token. Copy the long eyJhIjoi... text Cloudflare shows for the tunnel")
    return text
