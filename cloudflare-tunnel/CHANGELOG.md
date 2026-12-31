# Changelog

## 0.5.9

- Rebuilt on the latest Home Assistant base image (2026.12.0). Nothing else changes.

## 0.5.8

- **Lighter panel.** While nothing changes, an open panel gets a very short answer on each 5-second refresh, not the whole page again. The panel also starts without a host name lookup, and it clears a "Cannot reach the app" message as soon as the app answers.
- The code for live options and phone switches is now shared by the apps. It works as before.

## 0.5.7

- Rebuilt on the latest Home Assistant base image (2026.11.1). Nothing else changes.

## 0.5.6

- **Exit button.** The panel header has an Exit button that returns to this app's page in Home Assistant.

## 0.5.5

- **Security:** rebuilt with the Alpine security updates the earlier image missed (OpenSSL 3.5.10, Python 3.14.11, SQLite 3.54.1). Nothing else changes.

## 0.5.4

- **Lower memory use.** cloudflared now starts with a soft Go memory limit (`GOMEMLIMIT=48MiB`, `GOGC=50`), so it collects garbage sooner and returns memory to the system. It is a soft limit: cloudflared is never stopped for exceeding it.

## 0.5.3

- **Faster country filter.** Connections to Home Assistant are now pooled and shared by all visitors instead of being owned by one visitor connection, so a new visitor connection no longer pays a fresh connect and TLS handshake to Home Assistant. Idle connections are kept for 60 seconds (was 30), up to 16 are kept ready, and a connection Home Assistant closed meanwhile is replaced transparently. Changing the origin drops the pooled connections.

## 0.5.2

- **The country filter no longer slows Home Assistant down.** It used to open a new connection to Home Assistant (with a full TLS handshake) for every single request, which made the mobile app and the web UI feel sluggish. It now keeps connections alive and reuses one upstream connection per visitor connection, while still checking every request's own country. Bodies, chunked responses, `HEAD`/`304`, `Expect: 100-continue` and WebSockets are passed through as before; a request with conflicting `Content-Length`/`Transfer-Encoding` is refused with 400.

## 0.5.1

- **A country edit can no longer leave the panel saying the tunnel token was rejected.** cloudflared's "invalid tunnel secret" line is only treated as a rejected token while the connector has not connected yet; after a connection registers, it is a passing server message and the flag clears.
- Panel edits never write an empty `tunnel_token` back: if the Supervisor answers without the token this run uses, the one in use is kept and a warning is logged.

## 0.5.0

- **Guided Zero Trust token setup.** The Set up card has **Create a tunnel in Zero Trust** (opens the Tunnels page) and **Paste tunnel token**: the token is checked, saved as `tunnel_token` (never over a `!secret`) and masked in logs. A tunnel token only runs that one tunnel and has no API rights, so it is the least-access way to set up. Sign in with Cloudflare stays, but its token is issued by Cloudflare and can't be named or narrowed; the panel now says so.

## 0.4.1

- **Cloudflare networks are trusted by default.** The `trusted_proxies` list the app adds to `configuration.yaml` now includes Cloudflare's published IPv4 and IPv6 ranges next to the app's own network. Ranges already trusted are not added twice; an inline list that lacks them is left alone and the panel shows the full snippet.

## 0.4.0

- **Country restriction.** New options `geoip_allowed_countries` and `geoip_blocked_countries` (two-letter codes such as `MY`, `SG`). Visitors from other countries get HTTP 403 before anything reaches Home Assistant. The country is the `CF-IPCountry` header Cloudflare adds, so no database or extra token is needed. List changes apply without a restart; the panel shows how many requests were refused. Off by default.
- With the filter on, the tunnel route goes through a small proxy inside the app (`http://127.0.0.1:36501`); the usual tunnel check and rollback apply. With a Zero Trust token, set the hostname's service to that address yourself (see DOCS).

## 0.3.12

- Shared panel update: tables can have tabs, sortable headings and dropdown filters (used by Grocery Price Tracker).

## 0.3.11

- **Shared panel update:** tables can have a search box, and a long address in a message now wraps instead of running past the card on a phone. Nothing else changes in this app's panel.

## 0.3.10

- **Shared panel update:** tables can now show price-matrix cells, columns that stay put while you scroll sideways, and a note line. A table no longer makes the page wider than a phone screen.

## 0.3.9

- **Shared panel update:** multi-line text boxes in panel forms now keep their line breaks. Nothing changes in this app's panel.

## 0.3.8

- **Shared panel update:** the panel can now show forms with several fields, tables with per-row buttons, and type-ahead pickers (used by Grocery Price Tracker). Nothing changes in this app's panel.
- **Shared HTTPS helper:** a new streaming call for other apps; this app's requests are unchanged.

## 0.3.7

- **Image labels:** the maintainer is now given as the GitHub handle only, without an email address. No functional change.

## 0.3.6

- **Image security updates.** The image now applies Alpine's package updates when it is built (this release picks up fixes for krb5 and zlib), and the unused `tempio` binary from the base image is removed. No functional change.

## 0.3.5

- **`cloudflared` 2026.11.0** (was 2026.10.7), downloaded at build time and checked against the SHA-256 digests GitHub publishes for the release. No change to options or the panel.

## 0.3.4

- **The tunnel token is wrapped as a secret.** It is only revealed where it is put into cloudflared's environment; it cannot show up in a log line or a debug dump. The Cloudflare API token from the sign-in is masked in logs too.
- **Stricter internal checks.** The app's code now passes strict type checking: options and panel requests are validated where they enter the app, and the external hostname is a checked type. No visible change; the `/ssl` status file and the connector command keep their format.
- **Panel:** a hostname that is not text, or longer than a DNS name can be, is refused with a clear message.

## 0.3.3

- **Shared panel update (security):** the panel only accepts changes that come from its own page (a request from another web site is refused), every page it serves carries a Content-Security-Policy and may only be shown inside Home Assistant, and stalled or oversized requests are dropped. No visible change in this app.
- **State files are private.** Everything the app saves in `/data` is written atomically and readable by the app only.
- **The Supervisor token is masked** if it ever reaches a log line.
- **Outbound requests** to the Cloudflare API and the DNS-over-HTTPS lookup refuse redirects to plain http and oversized answers.
- **Tunnel routing files** (`config.yml` and its backup) are readable by the app only.
- **`/ssl/cloudflare-tunnel/status.json` is owner-only** (mode 0600; it was world-readable). SSL Cert Manager runs as root and reads it as before.

## 0.3.2

- **Two-level hostnames are caught in the panel.** When the public hostname is two levels below your domain (`ha.int.example.com`), the connector card explains that Cloudflare's free certificate doesn't cover it, and **Change hostname** is pre-filled with a one-level name (`ha.example.com`). Home Assistant's own certificate keeps working for the tunnel. The hint goes away once the public URL works, e.g. with an Advanced Certificate.
- **A clear reason for `SSLV3_ALERT_HANDSHAKE_FAILURE`.** This is how Cloudflare's edge answers when it has no certificate for the hostname. The check now says so and names what to check: a two-level name such as `a.b.example.com`, Universal SSL not active yet, or a DNS record that isn't proxied.

## 0.3.1

- **Docs:** Cloudflare Access breaks the Companion app (use a bypass for `/api/*`), and `caPool` adds to the system CAs.
- **The public URL check says why.** Instead of just "No answer from the public hostname", the panel and the log name the reason: the name does not resolve, the TLS certificate does not match (with a hint for two-level names such as `a.b.example.com`), the connection was refused, or nothing answered. A changed reason is logged once.
- **Local DNS overrides no longer break the check.** When the hostname resolves to a private address inside Home Assistant (local HTTPS setups often do this), the check looks it up in Cloudflare's public DNS and requests it through Cloudflare, as the Internet would.

## 0.3.0

- **Home Assistant's certificate is checked.** With the new **SSL Cert Manager** app, the tunnel no longer uses `noTLSVerify`:
  - With its HTTPS proxy on, traffic goes through the proxy and the certificate is checked against its trust bundle for a name the proxy serves.
  - With Home Assistant itself on HTTPS, Home Assistant's certificate is checked the same way.
  - The route follows changes in SSL Cert Manager by itself.
  - Without SSL Cert Manager nothing changes.
  - New option `origin_tls`: `auto` (default), `verify` (never skip the check) or `skip` (the 0.2 behaviour).
- **Tunnel check after every change.** After a new route, an origin change or new options, the app:
  1. waits for the connector to reconnect;
  2. requests `https://<hostname>/api/` (three tries);
  3. reads origin TLS errors from `cloudflared`'s log.

  If the change broke the tunnel, the previous route is **put back automatically** and you are notified with the reason, for example `x509: certificate signed by unknown authority`. A rolled-back route is not retried until SSL Cert Manager changes something.
- The panel shows the tunnel check and where traffic goes. **Check now** (formerly **Check public URL**) runs the check without changing anything.
- HTTP 502, 526 and 530 from the public URL are explained.
- The app maps `/ssl` to read SSL Cert Manager's files and to publish its own status in `/ssl/cloudflare-tunnel/status.json`.
- **Shared panel update:** buttons can upload files. No visible change in this app.

## 0.2.0

- **Sign in with Cloudflare.** Leave `tunnel_token` empty and the panel walks through the setup: **Sign in with Cloudflare** opens Cloudflare's sign-in, you pick your domain, confirm the suggested hostname (e.g. `home.example.com`), and the app creates the tunnel, its DNS record and the route to Home Assistant, then starts the connector. **Change hostname** and **Sign out** are in the panel. The Zero Trust token setup keeps working as before.
- **Home Assistant proxy settings.** When the tunnel first connects, the app adds `use_x_forwarded_for` and `trusted_proxies` to `configuration.yaml` if they are missing, with a backup and Home Assistant's configuration check (restored if it fails). Home Assistant is only restarted when you click **Restart Home Assistant**. An `http:` block it cannot edit safely is left alone, and the panel shows the snippet.
- **Public URL check.** With `external_hostname` set, the panel links to the public URL and checks every 10 minutes that Home Assistant answers through it (and explains an HTTP 400 or 5xx).
- New option `external_hostname`. The app now maps the Home Assistant configuration folder (read-write) for the proxy settings.

## 0.1.2

- **Fixed: the app did not show in the app store.** The `run_parameters` schema entry was malformed (`$` outside `match(...)`), so the Supervisor rejected the whole config and hid the app. Blank entries and surrounding spaces are now accepted, as the app already ignored them.

## 0.1.1

- **Startup warning removed.** The service is now registered in the `user` bundle under `/etc/s6-overlay/user-bundles.d` instead of the deprecated `/etc/s6-overlay/s6-rc.d/user`, so s6-overlay no longer prints `defining user bundles in /etc/s6-overlay/s6-rc.d is deprecated`. No functional change.
- **Config cleanup.** Removed options that already match Home Assistant defaults, so the app passes the community app config linter. No behaviour change.

## 0.1.0

- First release. Runs the `cloudflared` connector for a remotely managed Cloudflare Tunnel: paste the tunnel's token from Cloudflare Zero Trust and the app keeps the connector running.
- **Watched connector:** the app restarts `cloudflared` if it exits (1, 2, 5, 10, 30, 60s back-off), shows its state, edge connections, restarts and version in a sidebar panel, and offers a **Restart connector** button.
- **Failure notifications:** phones are told when the tunnel has been down for about 30 seconds, and when it recovers. One switch per phone in the panel.
- **Token safety:** the token is passed through the `TUNNEL_TOKEN` environment variable, never the command line, the log or the panel. `!secret` works.
- **Pinned and verified binary:** `cloudflared` 2026.10.7 (≥ 2026.10.2 per Cloudflare's eMudhra CA advisory), downloaded at build time and checked against GitHub's published SHA-256 digest. Auto-update inside the container is off.
- **Run parameters:** optional `--edge-bind-address`, `--edge-ip-version`, `--grace-period`, `--ha-connections`, `--protocol`, `--region`, `--retries` and `--tag` flags; anything else is rejected.
- Derived from homeassistant-apps/app-cloudflared (MIT).
