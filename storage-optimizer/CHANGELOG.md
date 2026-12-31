# Changelog

## 0.1.11

- Rebuilt on the latest Home Assistant base image (2026.12.0). Nothing else changes.

## 0.1.10

- **Lighter panel.** While nothing changes, an open panel gets a very short answer on each 5-second refresh, not the whole page again. The panel also starts without a host name lookup, and it clears a "Cannot reach the app" message as soon as the app answers.
- The code for live options and phone switches is now shared by the apps. It works as before.

## 0.1.9

- Rebuilt on the latest Home Assistant base image (2026.11.1). Nothing else changes.

## 0.1.8

- **Exit button.** The panel header has an Exit button that returns to this app's page in Home Assistant.

## 0.1.7

- **Security:** rebuilt with the Alpine security updates the earlier image missed (Python 3.14.11, SQLite 3.54.1). Nothing else changes.

## 0.1.6

- Rebuilt on the current Alpine packages (busybox 1.37.0-r32, CVE-2026-140044).

## 0.1.5

- Shared panel update: tables can have tabs, sortable headings and dropdown filters (used by Grocery Price Tracker).

## 0.1.4

- **Shared panel update:** tables can have a search box, and a long address in a message now wraps instead of running past the card on a phone. Nothing else changes in this app's panel.

## 0.1.3

- **Shared panel update:** tables can now show price-matrix cells, columns that stay put while you scroll sideways, and a note line. A table no longer makes the page wider than a phone screen.

## 0.1.2

- **Shared panel update:** multi-line text boxes in panel forms now keep their line breaks. Nothing changes in this app's panel.

## 0.1.1

- **Shared panel update:** the panel can now show forms with several fields, tables with per-row buttons, and type-ahead pickers (used by Grocery Price Tracker). Nothing changes in this app's panel.

## 0.1.0

First release.

- **Overview:** free, used and total disk space, a 30-day chart of free space, and a warning (with a notification) when free space drops below a limit you set.
- **Where the space is:** the eight areas the Supervisor reports, app data per app, and the configuration folder per folder.
- **Recorder database:** **Purge** and **Purge and repack**. The result comes from watching the size of the database, because a repack can outlast the five minutes Home Assistant's answer is waited for.
- **Backups:** delete selected local backups that are not password-protected. A backup that also has a copy elsewhere keeps that copy.
- **Logs and caches:** empties `home-assistant.log` and deletes rotated logs and the text-to-speech cache. The card only appears when there is something to clean.
- **Automatic clean-up is off by default.** When switched on it runs once a day: logs and caches, and a recorder purge without a repack. Backups are only deleted when **Also delete old backups** is switched on as well.
- **Never touched:** the operating system, Docker, the host journal, other apps' data, `.storage`, `deps`, `custom_components` and the database files.
