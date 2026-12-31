# Changelog

## 0.3.5

- Rebuilt on the latest Home Assistant base image (2026.12.0). Nothing else changes.

## 0.3.4

- **Lighter panel.** While nothing changes, an open panel gets a very short answer on each 5-second refresh, not the whole page again. The panel also starts without a host name lookup, and it clears a "Cannot reach the app" message as soon as the app answers.
- The code for live options and phone switches is now shared by the apps. It works as before.

## 0.3.3

- Rebuilt on the latest Home Assistant base image (2026.11.1). Nothing else changes.

## 0.3.2

- **Exit button.** The panel header has an Exit button that returns to this app's page in Home Assistant.

## 0.3.1

- **Security:** rebuilt with the Alpine security updates the earlier image missed (OpenSSL 3.5.10, Python 3.14.11, SQLite 3.54.1). Nothing else changes.

## 0.3.0

- **Revoke tokens** (opt-in, option `allow_revoke`): backs up the auth store, stops Home Assistant, removes the chosen tokens, starts it again, and restores the backup if it does not come back. Needs the Supervisor `manager` role and read-write access to the configuration folder.
- **Stale sessions:** `stale_session_days` flags unused login sessions; each session has its own card with a Revoke button; **Clean up now** and optional daily **auto_cleanup** at `cleanup_hour`.

## 0.2.0

- **Renamed from API Key Manager to Token Manager.** The slug (`token_manager`) and image changed, so Home Assistant sees a new app: install Token Manager, then uninstall the old one. Review states and notes are not carried over.

## 0.1.12

- Shared panel update: tables can have tabs, sortable headings and dropdown filters (used by Grocery Price Tracker).

## 0.1.11

- **Shared panel update:** tables can have a search box, and a long address in a message now wraps instead of running past the card on a phone. Nothing else changes in this app's panel.

## 0.1.10

- **Shared panel update:** tables can now show price-matrix cells, columns that stay put while you scroll sideways, and a note line. A table no longer makes the page wider than a phone screen.

## 0.1.9

- **Shared panel update:** multi-line text boxes in panel forms now keep their line breaks. Nothing changes in this app's panel.

## 0.1.8

- **Shared panel update:** the panel can now show forms with several fields, tables with per-row buttons, and type-ahead pickers (used by Grocery Price Tracker). Nothing changes in this app's panel.

## 0.1.7

- **Image labels:** the maintainer is now given as the GitHub handle only, without an email address. No functional change.

## 0.1.6

- **Image security updates.** The image now applies Alpine's package updates when it is built (this release picks up fixes for krb5 and zlib), and the unused `tempio` binary from the base image is removed. No functional change.

## 0.1.5

- **Stricter internal checks.** The app's code now passes strict type checking: options, panel requests and saved reviews are validated where they enter the app. No visible change.
- **Fix:** a damaged review date in the saved state no longer stops the panel from loading; that review is shown without its date.
- **Panel:** a button request without a key, or with a note that is not text, is refused with a clear message.

## 0.1.4

- **Shared panel update (security):** the panel only accepts changes that come from its own page (a request from another web site is refused), every page it serves carries a Content-Security-Policy and may only be shown inside Home Assistant, and stalled or oversized requests are dropped. No visible change in this app.
- **State files are private.** Everything the app saves in `/data` is written atomically and readable by the app only.
- **The Supervisor token is masked** if it ever reaches a log line.

## 0.1.3

- **Shared panel update:** buttons can now upload files (SSL Cert Manager uses this to import certificates); the panel code stays identical across this repository's apps. No visible change in this app.

## 0.1.2

- **Panel:** can open external pages (e.g. a sign-in) in a new browser tab; the shared panel code is kept identical across this repository's apps. No visible change in this app.

## 0.1.1

- **Startup warning removed.** The service is now registered in the `user` bundle under `/etc/s6-overlay/user-bundles.d` instead of the deprecated `/etc/s6-overlay/s6-rc.d/user`, so s6-overlay no longer prints `defining user bundles in /etc/s6-overlay/s6-rc.d is deprecated`. No functional change.
- **Config cleanup.** Removed options that already match Home Assistant defaults, so the app passes the community app config linter. No behaviour change.

## 0.1.0

- Initial release.
- Lists the long-lived access tokens (API keys) of every Home Assistant user, read-only from the auth store. Token secrets are dropped while parsing.
- Each key shows its description, owner, created, last used, last IP and expiry.
- Flags: deactivated owner, expired, never used, unused (`unused_days`), vague description (`vague_words`), duplicate description, admin rights.
- Review per key: **Approve**, **Suspicious**, **Reset** and a note, kept in `/data`. Approved keys can be hidden.
- **How to revoke** guidance. The app never changes Home Assistant's accounts or tokens.
- Optional list of each user's login sessions.
- Notifications for new keys and read failures, with a switch per phone. Phones are found automatically.
