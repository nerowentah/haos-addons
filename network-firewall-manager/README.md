# Network Firewall Manager

See what your Home Assistant OS host exposes and talks to: the ports it listens on, the connections that are open, which service owns each port and where everything connects to on the internet. Optionally block a port or an outbound destination, with an automatic rollback.

- **Listening ports:** every open port, who is reachable (this host only, one interface, all interfaces), the service and process behind it.
- **Services:** the ports grouped by service, including the apps that publish ports.
- **Connections and outbound:** open connections, and where each process connects to, with first-seen times and optional host names.
- **Block rules (opt-in):** block an incoming port or an outgoing address. New rules undo themselves unless you confirm them.

Nothing is blocked unless you switch on **Enforce firewall rules**. See [DOCS.md](DOCS.md).
