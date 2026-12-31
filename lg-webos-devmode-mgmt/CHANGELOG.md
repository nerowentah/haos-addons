# Changelog

## 1.14.6

- Rebuilt on the latest Home Assistant base image (2026.12.0). Nothing else changes.

## 1.14.5

- **Lighter panel.** While nothing changes, an open panel gets a very short answer on each 5-second refresh, not the whole page again. The panel also starts without a host name lookup, and it clears a "Cannot reach the app" message as soon as the app answers.

## 1.14.4

- Rebuilt on the latest Home Assistant base image (2026.11.1). Nothing else changes.

## 1.14.3

- **Exit button.** The panel header has an Exit button that returns to this app's page in Home Assistant.

## 1.14.2

- **Security:** rebuilt with the Alpine security updates the earlier image missed (Python 3.14.11, SQLite 3.54.1). Nothing else changes.

## 1.14.1

- **The TV card shows how the TV was read and whether the Companion is connected.** New lines: **Read via** (Companion or SSH) and **Companion** (Connected, Not reachable or Secret refused). With `app_secret` set, the app now tells the Companion about once a minute that Home Assistant is here (`GET /v1/ping`, which reads no token), so the TV's own status screen can show **Connected** with this server's address. A refused secret stops the pings until the option changes.

## 1.14.0

- **Read the TV through the DevMode Companion app instead of SSH.** The new per-TV options `app_secret` (the 12-character code the Companion shows) and `app_port` (default 9981) make the app ask the Companion on the TV for the token and the TV's own time left. Without a working Companion it falls back to SSH as before, and `passphrase` is optional when `app_secret` is set. If the TV forbids the Companion to read the token (an unrooted TV), the time left is still shown and the saved token stays in use. A wrong `app_secret` is reported once. The Companion itself lives in the `webos-addons` repository (`DevMode-Companion`), with a build for rooted TVs and one for unrooted TVs.

## 1.13.5

- Shared panel update: tables can have tabs, sortable headings and dropdown filters (used by Grocery Price Tracker).

## 1.13.4

- **Shared panel update:** tables can have a search box, and a long address in a message now wraps instead of running past the card on a phone. Nothing else changes in this app's panel.

## 1.13.3

- **Shared panel update:** tables can now show price-matrix cells, columns that stay put while you scroll sideways, and a note line. A table no longer makes the page wider than a phone screen.

## 1.13.2

- **Shared panel update:** multi-line text boxes in panel forms now keep their line breaks. Nothing changes in this app's panel.

## 1.13.1

- **Shared panel update:** the panel can now show forms with several fields, tables with per-row buttons, and type-ahead pickers (used by Grocery Price Tracker). Nothing changes in this app's panel.

## 1.13.0

- **The TV's own countdown is shown as Time left.** With `host` set, the app now asks the TV's Developer Mode service for the session time the TV itself counts down (the number in its Developer Mode app) and shows it as **Time left**, with **LG reports** next to it. If the TV cannot be read, LG's value is shown as before. That explains why the panel used to say 1000 h while the TV said 980 h: LG's answer was taken right after a renewal and the TV keeps its own, older countdown until a renewal is made on the TV itself. **LG reports** is the value that decides when the session expires.
- **Time left from** shows when the value was taken, and the log names a gap of more than 24 hours between the two clocks once.
- The read is a second fixed, read-only command over the SSH login the app already uses. Nothing on the TV is changed.

## 1.12.0

- **Warns when a session is running out.** When LG says a TV's session has less than 168 hours (7 days) left, the TV's card shows **N h left** in place of *Renewed*, the log has a warning, and you get one notification (when `notify_on_failure` is on). A freshly renewed session has far more than that, so this means renewals are being accepted without extending the session. The alert is armed again once the time left is back above 168 hours.
- **Time left counts down.** The card used to show the value from the last renewal until the next one. It now subtracts the time passed since LG reported it, and keeps counting when a later renewal fails or LG gives no time.

## 1.11.0

- **No upper limit on the renewal interval.** `interval_hours` used to stop at 168 (7 days). It now accepts any value from 48 up, so a TV whose session lasts 1000 hours can be renewed as rarely as you like. Keep it well below the session length: a renewal that comes after the session has expired cannot bring it back.
- **The minimum is now 48 hours** (it was 1). **If you saved a lower value, such as 24, the app now renews every 48 hours** and says so in its log at start. Your saved value is left as it is; set it to 48 or more to clear the message.

## 1.10.0

- **Give the app the TV's SSH key yourself, so Key Server can stay off.** Two ways, both using the private key file you already have on a PC (the ares CLI saves it as `<device>_webos` in your `.ssh` folder):
  - **Upload SSH key** on the TV's card in the panel. The key goes straight into the app's private data folder.
  - The new masked `private_key` option per TV (it also accepts `!secret`). It wins over an uploaded key.
- The key must be the **private** key. A public key (`ssh-rsa ...`) cannot log in, and the app says so if you give it one. A key pasted as one line is repaired.
- With `private_key` set the app never contacts the TV's key server. If the TV refuses that key, the card shows **Replace the SSH key** and you get one notification.
- The card shows where the key came from under **SSH key**. Without a key of your own, the app still fetches it from the TV's key server as before.

## 1.9.0

- **Reads the token from the TV itself.** With the new per-TV options `host` (the TV's IP address), `port` (SSH port, default 9922) and `passphrase` (required with `host`: the 6-character code in the Developer Mode app), the app reads the TV's session token over SSH, the way `ares-novacom` does on a PC. It does so before each scheduled renewal and, with the new `media_player` option, each time Home Assistant's LG webOS TV integration reports that the TV turned on.
- **Same token:** the session is checked with LG and the card's **Time left** is refreshed.
- **Different token:** you get a notification, the app saves the TV's token as the `token` option and renews with it. A `!secret` reference or a custom `url` is never overwritten: the app then uses the new token until it restarts and asks you to update the value.
- **New card states:** *Dev Mode off on TV*, *Turn on Key Server*, *Check the passphrase* and *TV host key changed*, each with one notification, plus **TV token**, **Last TV check** and a **Check TV now** button.
- **The SSH key** is downloaded from the TV's key server (switch Key Server on once) and kept as the TV sends it, encrypted with the passphrase. `host` and `passphrase` are masked in the Configuration tab and accept `!secret`. The token read from the TV is not written to the app's data folder.
- TVs without `host` work exactly as before.

## 1.8.1

- **Image labels:** the maintainer is now given as the GitHub handle only, without an email address. No functional change.

## 1.8.0

- **Tells you when the TV needs a new sign-in.** When LG no longer accepts a TV's token (`ERR_005`, *Check user session*, or a sign-in page instead of an answer), the TV's card shows **Sign in on TV** and you get one notification with the steps: sign in to the Developer Mode app on the TV with your LG account email and password, then save the TV's new token. This happens after the Developer Mode app updates itself and asks you to sign in again. It is not retried, because a token LG has dropped does not come back.
- **Every renewal is verified.** After LG accepts a renewal, the app asks LG's status address whether the session is alive and how long it has left. The TV's card shows it as **Time left**. A custom `url` is verified only when it points at `developer.lge.com`.
- **An unreadable answer is now a failure.** An empty answer or a web page used to count as a successful renewal, so a session could expire while the panel said *Renewed*. It is now retried and then reported.
- **Docs:** sessions last up to 1000 hours on current TVs (about 50 on older firmware), and a new section covers what to do after a sign-in on the TV.

## 1.7.13

- **Image security updates.** The image now applies Alpine's package updates when it is built (this release picks up fixes for krb5 and zlib), and the unused `tempio` binary from the base image is removed. No functional change.

## 1.7.12

- **Session tokens are wrapped as secrets.** A TV's renewal address (which carries the session token) is only revealed where the request is sent; it cannot show up in a log line or a debug dump.
- **Stricter internal checks.** The app's code now passes strict type checking: options and panel requests are validated where they enter the app. `interval_hours` and `retries` are kept inside the ranges the Configuration tab allows (1-168 and 0-10). No visible change.
- **Panel:** a Renew now request without a TV is refused with a clear message.

## 1.7.11

- **Shared panel update (security):** the panel only accepts changes that come from its own page (a request from another web site is refused), every page it serves carries a Content-Security-Policy and may only be shown inside Home Assistant, and stalled or oversized requests are dropped. No visible change in this app.
- **State files are private.** Everything the app saves in `/data` is written atomically and readable by the app only.
- **The Supervisor token is masked** if it ever reaches a log line.
- **Quieter diagnostics.** When no Supervisor token is found, the app no longer logs the content of small files in `/run`; it lists names only, at debug level.

## 1.7.10

- **Shared panel update:** buttons can now upload files (SSL Cert Manager uses this to import certificates); the panel code stays identical across this repository's apps. No visible change in this app.

## 1.7.9

- **Panel:** can open external pages (e.g. a sign-in) in a new browser tab; the shared panel code is kept identical across this repository's apps. No visible change in this app.

## 1.7.8

- **Startup warning removed.** The service is now registered in the `user` bundle under `/etc/s6-overlay/user-bundles.d` instead of the deprecated `/etc/s6-overlay/s6-rc.d/user`, so s6-overlay no longer prints `defining user bundles in /etc/s6-overlay/s6-rc.d is deprecated`. No functional change.
- **Config cleanup.** Removed options that already match Home Assistant defaults, so the app passes the community app config linter. No behaviour change.

## 1.7.7

- Shared panel update: buttons can ask for a line of text, and cards can list plain rows without a button (used by API Key Manager). This app's panel looks the same.

## 1.7.6

- **`!secret` works with live changes.** Options that use `!secret name` are now resolved when you edit them in the Configuration tab or flip a panel switch. Before, the app read the literal `!secret …` text as the value. A panel switch now writes the reference back, never the secret value, and does nothing if Home Assistant can't be reached. A new secret needs an app restart. See *Passwords and secrets* in the docs.
- **Custom renewal `url` is masked** in the Configuration tab and must be `https://`, since it carries the session token. An `http://` URL is now a configuration error.
- **Log level** (`log_level`, default `info`): `trace`, `debug`, `info`, `notice`, `warning`, `error` or `fatal`. It applies without a restart.

## 1.7.5

- **LG maintenance windows** (`maintenance_windows`, default `daily 00:00-06:00`, Home Assistant's timezone). No renewal is attempted inside a window: a renewal due then waits until it ends, and **Renew now** says when that is. The Schedule card shows the windows.
- **Back-off when LG's developer site is down for maintenance.** An HTTP 503 or a maintenance page shows **LG maintenance** on the TV, and it isn't counted as a failure, so no alert is sent. Retries come after 30 min, doubling up to 6 h, then the normal interval resumes after the next success.

## 1.7.4

- **Fixed the Supervisor warning** `Option 'notification_overrides' does not exist in the schema`, logged every 30 seconds. The one-time move of the old per-phone switches into the panel looked for the option in `/data/options.json`, which the Supervisor already filters to the schema, so it never ran. It now reads the stored options, keeps any phone switch you already set in the panel, and removes the option.
- **Shared panel update:** optional large figures, progress bars, bar charts and a collapsible switch list (used by TNB Usage Checker). This app's panel looks the same.

## 1.7.3

- The panel stops polling while it is hidden (another tab, or the sidebar panel closed).
- Python bytecode is precompiled in the image, for a faster start with nothing written at runtime.

## 1.7.2

- **No more crash loop on a bad configuration** (for example no TVs yet). The app stays up, and the panel shows what to fix with an example. It starts by itself once the options are valid.
- **Runs as a proper s6-overlay service.** The `legacy-cont-init` / `legacy-services` / `s6-rc.d is empty` log noise is gone, and a crash stops the app cleanly so the Supervisor watchdog can restart it.
- **Icons** on sections, cards, switches and buttons in the panel. The store icon is now 128×128 and the logo 250×100, with the new name.

## 1.7.1

- Renamed from **LG webOS Dev Session Auto Renew** to **LG webOS DevMode Mgmt** (sidebar: **LG DevMode**). The repository folder is now `lg-webos-devmode-mgmt/`. The slug, image, options and data are unchanged, so there is nothing to reconfigure.
- The panel can link straight to Home Assistant settings pages and ask for confirmation before an action (shared panel update).

## 1.7.0

- Phones are no longer typed into the Configuration tab. The app lists the Companion apps linked to this Home Assistant automatically (at start and every 5 minutes): new phones are notified by default and unlinked phones disappear.
- Per-phone switches live only in the panel's **Phones** card and are kept in `/data/phones.json`. Existing `notification_overrides` choices are migrated once and the option is removed.
- Log lines use local time from the first line (the container `TZ` is loaded before logging starts).

## 1.6.0

- New sidebar panel (ingress) styled like Home Assistant. It uses the live HA theme, including dark mode, and works on phones.
  - **TV cards:** status, last attempt, last success, next renewal, an **Auto renew** switch and a **Renew now** button.
  - **Schedule card:** a **Failure notifications** switch and a **Renew all now** button.
  - **Phones card:** one notification switch per phone.
- Switches apply immediately without a restart. Each one is saved to the app options, so it also shows in the Configuration tab. Configuration-tab edits (TVs, tokens, interval, retries) are now hot-reloaded within about 30 seconds.
- New optional per-session `enabled` option ("Auto renew"). A paused TV keeps its token and is skipped by the schedule.
- Discovered phones are written back to the options only when a new phone appears, not on every start.
- `BUILD_VERSION` is now passed into the image, so the panel shows the real version.

## 1.5.1

- Fix persisting the per-phone toggles: `POST /addons/self/options` now sends the payload as `{"options": {...}}`, so the merged `notification_overrides` actually reach the Configuration page instead of failing with HTTP 400 (they already applied in-memory for the current run).

## 1.5.0

- Add per-phone notification toggles: every discovered mobile app appears as a `notification_overrides` row with its own `notify` switch in the Configuration page, all on by default. Newly discovered phones are added with `notify: true` and existing rows keep their saved value (via `POST /addons/self/options`), so switching a phone off persists across restarts. Effective targets = discovered phones minus any rows with `notify: false`.
- Privacy: renewal URLs and the session token (masked or not) are no longer written to the logs. Startup and renewal lines now log only the session name; the `mask_token` helper was removed.

## 1.4.5

- Strip the trailing newline from s6 container-environment values so the merged `SUPERVISOR_TOKEN` produces a valid Authorization header.

## 1.4.4

- Fix supervisor token availability: merge the s6 container environment (`/run/s6/container_environment`) into the process environment before lookup, replicating `with-contenv` without needing an s6 shell wrapper.

## 1.4.3

- Diagnose missing container environment: when `SUPERVISOR_TOKEN` is unavailable, the add-on logs the full set of environment variable names and the contents of `/run` and `/run/supervisor` so the supervisor token mechanism can be identified.

## 1.4.2

- Grant `hassio_api` access and add supervisor-token diagnostics: when `SUPERVISOR_TOKEN` is missing from the container environment, the startup log now names the supervisor-related env vars that are present, making missing-API failures visible instead of silent.

## 1.4.1

- Make mobile-app target discovery resilient: targets are now drawn straight from the registered Home Assistant `notify` services (`notify.mobile_app_*`), so it keeps working even when the add-on token cannot list `device_tracker` entities.

## 1.4.0

- Replace the manual `notification_targets` list with automatic discovery of mobile apps: the add-on pulls the phone device names from the existing Home Assistant `device_tracker` entities and notifies every `notify.mobile_app_*` target that is registered (falling back to a persistent notification when none exist). Removes the `notification_targets` option from the Configuration page.

## 1.3.0

- Modernize the add-on Configuration page: add `translations/en.yaml` with a friendly label and description for every option (including the per-session fields), and update the schema so the dev-mode session `token` renders as a masked password input and the session `url` is validated as a URL.

## 1.2.0

- Failure notifications can now be pushed to Home Assistant mobile apps via `notification_targets` (list of `notify` entities such as `mobile_app_pixel_8`; a `notify.` prefix is stripped). When targets are configured they replace the persistent notification; with no targets the persistent notification behavior is unchanged.

## 1.1.0

- Move to the standalone public repository `nerowentah/haos-addons`; the add-on now lives at the repository root (`lg-webos-auto-renew/`) and is distributed as a prebuilt multi-arch image (`ghcr.io/nerowentah/lg-webos-auto-renew`) instead of being built on-device.
- Update for Home Assistant / Supervisor 2026.09:
  - Drop deprecated `build.yaml`; build directly from the multi-arch `ghcr.io/home-assistant/base:3.24` (Alpine) image.
  - Drop `armv7` support (deprecated in Supervisor 2026.09); supported architectures are now `aarch64` and `amd64`.
  - Repair the options schema so each session may provide a `token` **or** a `url` (both are optional).
  - Add `icon.png` / `logo.png` (2026.09 renders only PNG store assets).
- Repository moved from `Extensions/homeassistant-os/lg-webos-auto-renew` to `homeassistant-os/lg-webos-auto-renew`.

## 1.0.0

- Initial release.
- Multi-session support: each session accepts a `token` (dev-mode enable key) or a full LG API `url`.
- Configurable interval (`interval_hours` 1-168), per-session retries with exponential backoff.
- Optional Home Assistant `persistent_notification` when a renewal fails after all retries.
- Stdlib-only Python runner (no pip dependencies).
- Tokens are masked in all log output.
