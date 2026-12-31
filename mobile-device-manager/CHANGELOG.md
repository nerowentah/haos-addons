# Changelog

## 0.1.24

- Rebuilt on the latest Home Assistant base image (2026.12.0). Nothing else changes.

## 0.1.23

- **Lighter panel.** While nothing changes, an open panel gets a very short answer on each 5-second refresh, not the whole page again. The panel also starts without a host name lookup, and it clears a "Cannot reach the app" message as soon as the app answers.
- The code for live options and phone switches is now shared by the apps. It works as before.

## 0.1.22

- Internal code cleanup for a newer type checker. Nothing changes for you.

## 0.1.21

- Rebuilt on the latest Home Assistant base image (2026.11.1). Nothing else changes.

## 0.1.20

- **Exit button.** The panel header has an Exit button that returns to this app's page in Home Assistant.

## 0.1.19

- **Security:** rebuilt with the Alpine security updates the earlier image missed (Python 3.14.11, SQLite 3.54.1). Nothing else changes.

## 0.1.18

- Rebuilt on the current Alpine packages (busybox 1.37.0-r32, CVE-2026-140044).

## 0.1.17

- Shared panel update: tables can have tabs, sortable headings and dropdown filters (used by Grocery Price Tracker).

## 0.1.16

- **Shared panel update:** tables can have a search box, and a long address in a message now wraps instead of running past the card on a phone. Nothing else changes in this app's panel.

## 0.1.15

- **Shared panel update:** tables can now show price-matrix cells, columns that stay put while you scroll sideways, and a note line. A table no longer makes the page wider than a phone screen.

## 0.1.14

- **Shared panel update:** multi-line text boxes in panel forms now keep their line breaks. Nothing changes in this app's panel.

## 0.1.13

- **Shared panel update:** the panel can now show forms with several fields, tables with per-row buttons, and type-ahead pickers (used by Grocery Price Tracker). Nothing changes in this app's panel.

## 0.1.12

- **Image labels:** the maintainer is now given as the GitHub handle only, without an email address. No functional change.

## 0.1.11

- **Image security updates.** The image now applies Alpine's package updates when it is built (this release picks up fixes for krb5 and zlib), and the unused `tempio` binary from the base image is removed. No functional change.

## 0.1.10

- **Stricter internal checks.** The app's code now passes strict type checking: options, panel requests and Home Assistant's replies are validated where they enter the app. No visible change.
- **Fix:** an unexpected reply from Home Assistant's websocket is reported as a failed scan instead of stopping the app.
- **Panel:** a button request without a device is refused with a clear message.

## 0.1.9

- **Shared panel update (security):** the panel only accepts changes that come from its own page (a request from another web site is refused), every page it serves carries a Content-Security-Policy and may only be shown inside Home Assistant, and stalled or oversized requests are dropped. No visible change in this app.
- **State files are private.** Everything the app saves in `/data` is written atomically and readable by the app only.
- **The Supervisor token is masked** if it ever reaches a log line.

## 0.1.8

- **Shared panel update:** buttons can now upload files (SSL Cert Manager uses this to import certificates); the panel code stays identical across this repository's apps. No visible change in this app.

## 0.1.7

- **Panel:** can open external pages (e.g. a sign-in) in a new browser tab; the shared panel code is kept identical across this repository's apps. No visible change in this app.

## 0.1.6

- **Startup warning removed.** The service is now registered in the `user` bundle under `/etc/s6-overlay/user-bundles.d` instead of the deprecated `/etc/s6-overlay/s6-rc.d/user`, so s6-overlay no longer prints `defining user bundles in /etc/s6-overlay/s6-rc.d is deprecated`. No functional change.
- **Config cleanup.** Removed options that already match Home Assistant defaults, so the app passes the community app config linter. No behaviour change.

## 0.1.5

- Shared panel update: buttons can ask for a line of text, and cards can list plain rows without a button (used by API Key Manager). This app's panel looks the same.

## 0.1.4

- **`!secret` works with live changes.** Options that use `!secret name` are now resolved when you edit them in the Configuration tab or flip a panel switch. Before, the app read the literal `!secret …` text as the value. A panel switch now writes the reference back, never the secret value, and does nothing if Home Assistant can't be reached. A new secret needs an app restart. See *Passwords and secrets* in the docs.
- **Log level** (`log_level`, default `info`): `trace`, `debug`, `info`, `notice`, `warning`, `error` or `fatal`. It applies without a restart.
- `scan_minutes` now goes up to 10080 (7 days).

## 0.1.3

- Shared panel update: optional large figures, progress bars, bar charts and a collapsible switch list (used by TNB Usage Checker). This app's panel looks the same.

## 0.1.2

- Lighter scans:
  - Automation and script configs are cached and only re-read after they are edited or reloaded.
  - A scan keeps only the states it needs.
  - The loop sleeps until the next job instead of waking every 10 s.
- The panel stops polling while it is hidden (another tab, or the sidebar panel closed).
- Python bytecode is precompiled in the image, for a faster start with nothing written at runtime.

## 0.1.1

- **Runs as a proper s6-overlay service.** No `legacy-*` or `s6-rc.d is empty` log noise, and the app stops cleanly.
- **Icons** on sections, cards, linked items, switches and buttons in the panel. The store icon is now 128×128 and the logo 250×100.

## 0.1.0

- Initial release.
- Inventory of Home Assistant Companion app devices: last seen, battery, OS, notify service, registration state.
- Linked automations, scripts and scenes, found through the device, its sensors or calls to its notify service. Each has an **Edit** button that opens it in Home Assistant.
- Stale, duplicate and not-loaded flags, plus an **Ignore** button for devices you rarely use.
- Safe removal: the app re-checks the device right before removing it and asks for confirmation. It only removes devices that nothing uses, and never force-removes.
- Attention notifications when devices turn stale or scanning keeps failing, with a switch per phone. Phones are found automatically.
