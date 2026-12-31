# Changelog

## 0.1.7

- Rebuilt on the latest Home Assistant base image (2026.12.0). Nothing else changes.

## 0.1.6

- **Lighter panel.** While nothing changes, an open panel gets a very short answer on each 5-second refresh, not the whole page again. The panel also starts without a host name lookup, and it clears a "Cannot reach the app" message as soon as the app answers.
- The overview shows the time of the last read, not the seconds since then.
- The code for live options is now shared by the apps. It works as before.

## 0.1.5

- **Far fewer disk writes.** The list of destinations is saved every 15 minutes and when the app stops, not on every read of the host. The app could write about 600 MB a day before. Rules are still saved as soon as you confirm or remove them. After a power cut, up to 15 minutes of that list can be missing.

## 0.1.4

- **Fewer "Unknown" ports.** Ports other apps publish are named again (the app list was asked for in a way Home Assistant refuses), host-network apps' panels are named, and common system ports (rpcbind, DHCPv6, LLMNR, the HA Observer, go2rtc, HomeKit) have names.

## 0.1.3

- Rebuilt on the latest Home Assistant base image (2026.11.1). Nothing else changes.

## 0.1.2

- **Exit button.** The panel header has an Exit button that returns to this app's page in Home Assistant.

## 0.1.1

- **Security:** rebuilt with the Alpine security updates the earlier image missed (OpenSSL 3.5.10, Python 3.14.11, SQLite 3.54.1). Nothing else changes.

## 0.1.0

- First release: open ports, connections, services and outbound destinations of the Home Assistant OS host, and opt-in blocking of ports and destinations with an automatic rollback.
