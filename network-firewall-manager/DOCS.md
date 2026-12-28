# Network Firewall Manager

Home Assistant shows you its integrations, but not which ports the host is listening on or where it connects to. This app reads that from the host and shows it in one panel. It can also block ports and destinations, if you allow it to.

## Installation

1. Go to **Settings → Apps → App store**, open **⋮ → Repositories** and add:

   ```text
   https://github.com/nerowentah/haos-addons
   ```

2. Install **Network Firewall Manager** and **Start** it. No configuration is needed.
3. Open **Network Firewall** from the sidebar. Only administrators see it.

## Configuration

```yaml
enforce_rules: false
refresh_seconds: 5
rollback_seconds: 120
resolve_dns: false
notify_on_new_destination: false
protected_ports: []
```

| Option | Default | Description |
| --- | --- | --- |
| `enforce_rules` | `false` | Allows the panel to block ports and destinations. While off, the app never changes the firewall (it does not even run `nft`). |
| `refresh_seconds` | `5` | How often the host is read (2-60). |
| `rollback_seconds` | `120` | A new rule is removed again after this long unless you press **Confirm** (30-600). |
| `resolve_dns` | `false` | Show host names of outbound addresses. This sends the addresses to your DNS server. |
| `notify_on_new_destination` | `false` | Notify when something connects to an internet address it has not used before. |
| `protected_ports` | `[]` | Ports that can never be blocked, on top of the built-in 22, 53, 80, 443, 8099, 8123 and 22222. |

## The pages

- **Overview:** counts, the mode the app is in and the settings.
- **Ports & services:** listening ports (with a **Block** button) and the same ports grouped by service.
- **Traffic:** open connections (inbound and outbound) and outbound destinations grouped by process, with first-seen times. The first-seen list is saved every 15 minutes and when the app stops, to spare the disk.
- **Rules:** the block rules, **Add rule**, **Confirm** and **Remove all**.

## How blocking works

Rules live in their own nftables table, `inet nfm`. Home Assistant's and Docker's rules are never edited. Incoming rules drop traffic before it reaches the host or a published container port. Outgoing rules drop traffic leaving the host and traffic the host forwards for apps.

Safety:

- A new rule is **undone automatically** after the rollback timer unless you press **Confirm**. If a rule cuts you off, wait.
- Unconfirmed rules are not saved, so a restart also undoes them. Confirmed rules are applied again on start.
- Rules for ports 22, 53, 80, 443, 8099, 8123, 22222 (and your `protected_ports`) are refused, as are rules for this host, link-local addresses and the Home Assistant network (172.30.0.0/16).
- Removing a rule never needs a confirmation.
- Switching **Enforce firewall rules** off removes the table again.
- Established connections are not cut: a rule stops new connections.

## What it needs

The app runs on the host network and sees the host's processes (`host_network`, `host_pid`) so it can show the real sockets and who owns them. Changing the firewall needs the `NET_ADMIN` capability, which Home Assistant grants when the app is installed. Reading needs nothing else. Process names usually stay empty, because reading other processes needs a permission the app does not ask for. The ports still show, named from the app that publishes them or from the port number; one on a random high port stays **Unknown**.

Before you uninstall the app, press **Remove all** so no rule outlives it (rules also disappear on a host reboot).

## Limits

- The lists are a snapshot of what is open right now: a connection that opens and closes between two refreshes is not seen.
- Rules block by address, not by name. Services behind changing addresses need more than one rule.
- IPv4 and IPv6 are both read and blocked.
