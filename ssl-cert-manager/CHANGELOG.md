# Changelog

## 0.2.5

- Rebuilt on the latest Home Assistant base image (2026.12.0). Nothing else changes.

## 0.2.4

- **Lighter panel.** While nothing changes, an open panel gets a very short answer on each 5-second refresh, not the whole page again. The panel also starts without a host name lookup, and it clears a "Cannot reach the app" message as soon as the app answers.
- The code for live options and phone switches is now shared by the apps. It works as before.

## 0.2.3

- Rebuilt on the latest Home Assistant base image (2026.11.1). Nothing else changes.

## 0.2.2

- **Exit button.** The panel header has an Exit button that returns to this app's page in Home Assistant.

## 0.2.1

- **Security:** rebuilt with the Alpine security updates the earlier image missed (OpenSSL 3.5.10, Python 3.14.11, SQLite 3.54.1). Nothing else changes.

## 0.2.0

- **Named, least-privilege API token.** The Add a certificate card has **Name the API token** and **Create API token**. The link opens Cloudflare's token page with your name and only Zone → Zone → Read, Zone → DNS → Edit and Zone → SSL and Certificates → Edit ticked; you pick the one zone there. No account or organization access is needed. The app still never asks for, or stores, anything more powerful.

## 0.1.11

- Shared panel update: tables can have tabs, sortable headings and dropdown filters (used by Grocery Price Tracker).

## 0.1.10

- **Shared panel update:** tables can have a search box, and a long address in a message now wraps instead of running past the card on a phone. Nothing else changes in this app's panel.

## 0.1.9

- **Shared panel update:** tables can now show price-matrix cells, columns that stay put while you scroll sideways, and a note line. A table no longer makes the page wider than a phone screen.

## 0.1.8

- **Shared panel update:** multi-line text boxes in panel forms now keep their line breaks. Nothing changes in this app's panel.

## 0.1.7

- **Shared panel update:** the panel can now show forms with several fields, tables with per-row buttons, and type-ahead pickers (used by Grocery Price Tracker). Nothing changes in this app's panel.
- **Shared HTTPS helper:** a new streaming call for other apps; this app's requests are unchanged.

## 0.1.6

- **Image labels:** the maintainer is now given as the GitHub handle only, without an email address. No functional change.

## 0.1.5

- **Image security updates.** The image now applies Alpine's package updates when it is built (this release picks up fixes for krb5 and zlib), and the unused `tempio` binary from the base image is removed. No functional change.
- **Known advisories** for the Python modules Alpine ships with certbot (urllib3, anyio, setuptools, cryptography) are reviewed and listed in the repository's `SECURITY.md`; none can be reached in this app.

## 0.1.4

- **The Cloudflare API token is wrapped as a secret.** It is only revealed where certbot's credentials file is written and where Cloudflare's API is called; it cannot show up in a log line or a debug dump.
- **Stricter internal checks.** The app's code now passes strict type checking: options, panel requests and the saved certificate list are validated where they enter the app. No visible change; the files in `/ssl` and `status.json` keep their format.
- **Fix:** a damaged entry in the saved certificate list is ignored instead of stopping the panel, the renewal check or the status file.

## 0.1.3

- **Shared panel update (security):** the panel only accepts changes that come from its own page (a request from another web site is refused), every page it serves carries a Content-Security-Policy and may only be shown inside Home Assistant, and stalled or oversized requests are dropped. No visible change in this app.
- **State files are private.** Everything the app saves in `/data` is written atomically and readable by the app only.
- **Files in `/ssl` are owner-only.** Certificates, chains, the CA trust bundle and `status.json` are now written with mode 0600 like the private keys (they were world-readable, 0644). Home Assistant and apps that run as root read them as before; existing files are tightened the next time the app publishes. An add-on that runs as a non-root user can no longer read them.
- **The Supervisor token is masked** if it ever reaches a log line.
- **Outbound requests** to the Cloudflare API and the DNS-over-HTTPS lookup refuse redirects to plain http and oversized answers.

## 0.1.2

- **A clear reason for `SSLV3_ALERT_HANDSHAKE_FAILURE`.** This is how Cloudflare's edge answers when it has no certificate for the hostname. The check now says so and names what to check: a two-level name such as `a.b.example.com`, Universal SSL not active yet, or a DNS record that isn't proxied.

## 0.1.1

- **Proxy options**, like the official NGINX SSL proxy:
  - `proxy_hsts` adds a `Strict-Transport-Security` header (off by default).
  - `proxy_real_ip` passes the visitor's address on to Home Assistant. Through Cloudflare Tunnel it works by default (`apps`). Set `cloudflare` to trust Cloudflare's IP ranges when port 8443 is forwarded through Cloudflare's proxy.
  - The proxy card shows both settings.
- **Docs:** local DNS pitfalls (HTTPS/SVCB records, IPv6, Pi-hole forwarding, the Companion app's external URL).
- **The Cloudflare Tunnel check says why.** Instead of just "No answer from the public hostname", the panel and the log name the reason: the name does not resolve, the TLS certificate does not match (with a hint for two-level names such as `a.b.example.com`), the connection was refused, or nothing answered. A changed reason is logged once.
- **Local DNS overrides no longer break the check.** When the hostname resolves to a private address inside Home Assistant (local HTTPS setups often do this), the check looks it up in Cloudflare's public DNS and requests it through Cloudflare, as the Internet would.

## 0.1.0

- First release. One place for your TLS certificates:
  - **Let's Encrypt** through Cloudflare DNS-01, wildcards included, with no open port. Renewed automatically.
  - **Cloudflare Origin CA** certificates (15 years, trusted by Cloudflare). Revoked when deleted.
  - **Imports:** a certificate with its key, a CA to trust, or a CA with its key. A CA with its key issues certificates for local names and IP addresses, and the app renews them.
- **Published to `/ssl/ssl-cert-manager/`.** Each certificate gets its own folder, plus `default/`, a trust bundle (Cloudflare's Origin CA roots and your CAs) and `status.json` for other apps. Optionally the default certificate also goes to `/ssl/fullchain.pem` and `/ssl/privkey.pem`, but only where no other app or person put a file.
- **Secure local access:**
  - An **HTTPS proxy** on port 8443 serves every certificate by name, forwards WebSockets and keeps Home Assistant on `http://`. Home Assistant's `trusted_proxies` are added for it.
  - Optionally, **Home Assistant itself on HTTPS**: `ssl_certificate` is added to `configuration.yaml` with a backup and Home Assistant's configuration check, and Home Assistant restarts only when you click.
- **Cloudflare Tunnel check.** After every certificate or proxy change, the app checks that Home Assistant still answers through the Cloudflare Tunnel app, and notifies you when it does not.
- **Notifications** for failed renewals, certificates close to expiry and a failing tunnel check. One switch per phone in the panel.
- **The panel can upload files** (shared panel update), used to import certificates.
