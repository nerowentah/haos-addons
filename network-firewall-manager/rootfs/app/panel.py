"""The panel's view model: pages, cards and tables built from the last snapshot (nothing here reads the host)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import services
from config import Config
from webui import action, cell, column, field, notice, stat, table, table_row, toggle

if TYPE_CHECKING:
    from main import App, Snapshot

MAX_ROWS = 300
PORTS_SHOWN = 12
EXPOSURE_TONE = {"all": "warn", "lan": "off", "loopback": "ok"}
SCOPE_LABEL = {"public": "Internet", "private": "Local network", "loopback": "This host"}
PAGES = [
    {"id": "overview", "title": "Overview", "icon": "mdi:shield-check"},
    {"id": "ports", "title": "Ports & services", "icon": "mdi:lan"},
    {"id": "traffic", "title": "Traffic", "icon": "mdi:lan-connect"},
    {"id": "rules", "title": "Rules", "icon": "mdi:shield-lock"},
]


def state(app: App) -> dict[str, object]:
    config = app.view_config()
    snap = app.snapshot
    sections: list[dict[str, object]] = [
        {"page": "overview", "title": "Overview", "icon": "mdi:shield-check", "cards": _overview(app, snap, config)},
        {"page": "ports", "title": "Listening ports", "icon": "mdi:lan", "cards": [_ports_card(app, snap)]},
        {"page": "ports", "title": "Services", "icon": "mdi:puzzle", "cards": [_services_card(snap)]},
        {"page": "traffic", "title": "Connections", "icon": "mdi:lan-connect", "cards": [_connections_card(snap)]},
        {"page": "traffic", "title": "Outbound", "icon": "mdi:web", "cards": [_outbound_card(app, snap)]},
        {"page": "rules", "title": "Rules", "icon": "mdi:shield-lock", "cards": _rules_cards(app, config)},
    ]
    mode = "enforcing" if config.enforce_rules else "look-only"
    return {
        "title": "Network Firewall Manager",
        "subtitle": f"Version {app.version} · {mode}",
        "pages": PAGES,
        "sections": sections,
    }


def _overview(app: App, snap: Snapshot | None, config: Config) -> list[dict[str, object]]:
    listeners = snap.listeners if snap else ()
    exposed = [x for x in listeners if x.exposure != "loopback"]
    public = [d for d in (snap.destinations if snap else ()) if d.scope == "public"]
    if config.enforce_rules:
        status = notice("Rule enforcement is ON: block rules are applied to the host firewall.", "warn")
    else:
        status = notice("Look-only mode: the app reads ports and connections and never changes the firewall.", "ok")
    ago = max(int((app.clock() - snap.at).total_seconds()), 0) if snap else 0
    cards: list[dict[str, object]] = [
        {
            "id": "summary",
            "title": "Network overview",
            "icon": "mdi:lan",
            "subtitle": f"Updated {ago} s ago" if snap else "Reading the host...",
            "stats": [
                stat("Listening ports", len(listeners)),
                stat("Reachable from the network", len(exposed)),
                stat("Open connections", len(snap.connections) if snap else 0),
                stat("Internet destinations", len(public)),
                stat("Active rules", len(app.firewall.active)),
            ],
            "notice": status,
            "actions": [action("refresh", "Refresh", icon="mdi:refresh")],
        },
        {
            "id": "settings",
            "title": "Settings",
            "icon": "mdi:cog",
            "subtitle": "The numbers are edited in the Configuration tab",
            "stats": [
                stat("Refresh", config.refresh_seconds, "s"),
                stat("Rollback timer", config.rollback_seconds, "s"),
                stat("Protected ports", len(config.protected_ports)),
            ],
            "toggles": [
                toggle(
                    "enforce_rules",
                    "Enforce firewall rules",
                    config.enforce_rules,
                    "Lets this panel block ports and destinations. Off: the firewall is never touched",
                    icon="mdi:shield-lock",
                ),
                toggle(
                    "resolve_dns",
                    "Look up host names",
                    config.resolve_dns,
                    "Reverse DNS of outbound addresses (sends the addresses to your DNS server)",
                    icon="mdi:dns",
                ),
                toggle(
                    "notify_on_new_destination",
                    "Notify on new internet destinations",
                    config.notify_on_new_destination,
                    "Phones are found automatically; without one a persistent notification is used",
                    icon="mdi:cellphone-message",
                ),
            ],
        },
    ]
    if app.last_message:
        text, tone = app.last_message
        cards.insert(0, {"id": "last", "title": "Last event", "icon": "mdi:information", "notice": notice(text, tone)})
    if snap and not snap.process_info:
        cards.append(
            {
                "id": "noproc",
                "title": "Process names unavailable",
                "icon": "mdi:information",
                "notice": notice(
                    "The host's processes cannot be read, so ports show no process name. Services are still "
                    "recognised by port number and by the apps that publish ports.",
                    "warn",
                ),
            }
        )
    return cards


def _port_actions(app: App, item: services.Listener) -> list[dict[str, object]]:
    if item.exposure == "loopback":
        return []
    locked = not app.view_config().enforce_rules
    protected = item.port in app.config.protected_ports
    return [
        action(
            "block.port",
            "Block",
            {"proto": item.proto, "port": item.port},
            disabled=locked or protected,
            reason="Protected port" if protected else "Turn on rule enforcement",
            confirm=f"Block incoming {item.proto} port {item.port} ({item.service})? The rule is undone after "
            f"{app.config.rollback_seconds} s unless you confirm it on the Rules page.",
            danger=True,
            icon="mdi:shield-lock",
        )
    ]


def _ports_card(app: App, snap: Snapshot | None) -> dict[str, object]:
    rows = [
        table_row(
            f"{x.proto}:{x.port}:{x.exposure}",
            {
                "port": cell(x.port, strong=True, sub=x.proto.upper()),
                "service": cell(x.service, sub=x.process if x.process and x.process != x.service else ""),
                "exposure": cell(services.EXPOSURE_LABEL[x.exposure], tone=EXPOSURE_TONE[x.exposure], sub=x.bind),
                "where": cell(f"container {x.container}" if x.container else "host"),
            },
            actions=_port_actions(app, x),
            group=x.exposure,
        )
        for x in (snap.listeners if snap else ())
    ][:MAX_ROWS]
    return {
        "id": "ports",
        "wide": True,
        "title": "Listening ports",
        "icon": "mdi:lan",
        "subtitle": "Every port the host accepts connections on, most exposed first",
        "table": table(
            [
                column("port", "Port"),
                column("service", "Service"),
                column("exposure", "Reachable from"),
                column("where", "Runs in"),
            ],
            rows,
            empty="Nothing is listening (or the host cannot be read)",
            search="Search ports and services",
            sortable=True,
        ),
    }


def _most_exposed(items: list[services.Listener]) -> str:
    return min((i.exposure for i in items), key=lambda e: services.EXPOSURE_ORDER[e])


def _services_card(snap: Snapshot | None) -> dict[str, object]:
    groups = services.by_service(list(snap.listeners) if snap else [])
    rows = []
    for name, items in groups.items():
        worst = _most_exposed(items)
        ports = ", ".join(f"{i.port}/{i.proto}" for i in items[:PORTS_SHOWN]) + (
            " ..." if len(items) > PORTS_SHOWN else ""
        )
        rows.append(
            table_row(
                name,
                {
                    "service": cell(name, strong=True, sub=", ".join(sorted({i.process for i in items if i.process}))),
                    "ports": ports,
                    "exposure": cell(services.EXPOSURE_LABEL[worst], tone=EXPOSURE_TONE[worst]),
                },
            )
        )
    return {
        "id": "services",
        "wide": True,
        "title": "Services",
        "icon": "mdi:puzzle",
        "subtitle": "The listening ports grouped by the service that owns them",
        "table": table(
            [column("service", "Service"), column("ports", "Ports"), column("exposure", "Most exposed")],
            rows[:MAX_ROWS],
            empty="No services found",
            search="Search services",
            sortable=True,
        ),
    }


def _connections_card(snap: Snapshot | None) -> dict[str, object]:
    rows = [
        table_row(
            f"c{i}",
            {
                "direction": cell(c.direction, tone="warn" if c.direction == "inbound" else ""),
                "process": c.process or "-",
                "local": c.local,
                "remote": cell(f"{c.remote_ip}:{c.remote_port}", sub=SCOPE_LABEL[c.scope]),
                "state": f"{c.proto.upper()} {c.state.lower()}",
            },
            group=c.direction,
        )
        for i, c in enumerate(snap.connections if snap else ())
        if c.direction != "local"
    ][:MAX_ROWS]
    return {
        "id": "connections",
        "wide": True,
        "title": "Open connections",
        "icon": "mdi:lan-connect",
        "subtitle": "Connections to and from other machines (traffic inside this host is left out)",
        "table": table(
            [
                column("direction", "Direction"),
                column("process", "Process"),
                column("local", "Local address"),
                column("remote", "Remote address"),
                column("state", "State"),
            ],
            rows,
            empty="No open connections",
            search="Search connections",
            sortable=True,
            row_filter="Direction",
        ),
    }


def _outbound_card(app: App, snap: Snapshot | None) -> dict[str, object]:
    seen = app.store.section("seen")
    locked = not app.view_config().enforce_rules
    rows = []
    for d in (snap.destinations if snap else ())[:MAX_ROWS]:
        entry = seen.get(d.key)
        first = str(entry.get("first", ""))[:16].replace("T", " ") if isinstance(entry, dict) else ""
        host = snap.names.get(str(d.remote_ip), "") if snap else ""
        ip_text = str(d.remote_ip)
        rows.append(
            table_row(
                d.key,
                {
                    "process": cell(d.process or "unknown", strong=True),
                    "destination": cell(f"{ip_text}:{d.remote_port}", sub=host or d.proto.upper()),
                    "scope": cell(SCOPE_LABEL[d.scope], tone="warn" if d.scope == "public" else "off"),
                    "connections": d.connections,
                    "first": first or "-",
                },
                actions=[
                    action(
                        "block.dest",
                        "Block",
                        {"net": ip_text},
                        disabled=locked,
                        reason="Turn on rule enforcement",
                        confirm=f"Block all outgoing traffic to {ip_text}? The rule is undone after "
                        f"{app.config.rollback_seconds} s unless you confirm it on the Rules page.",
                        danger=True,
                        icon="mdi:shield-lock",
                    )
                ],
                group=d.scope,
            )
        )
    return {
        "id": "outbound",
        "wide": True,
        "title": "Outbound destinations",
        "icon": "mdi:web",
        "subtitle": "Where this host connects to, grouped by process (internet addresses first)",
        "table": table(
            [
                column("process", "Process"),
                column("destination", "Destination"),
                column("scope", "Where"),
                column("connections", "Open", align="right"),
                column("first", "First seen (UTC)"),
            ],
            rows,
            empty="No outbound connections right now",
            search="Search destinations",
            sortable=True,
            row_filter="Where",
        ),
    }


def _add_rule_action(config: Config) -> dict[str, object]:
    return action(
        "rule.add",
        "Add rule",
        disabled=not config.enforce_rules,
        reason="Turn on rule enforcement first",
        icon="mdi:plus",
        form_title="Block traffic",
        submit="Block",
        form=[
            field("direction", "Direction", "select", value="in", options=[("in", "Incoming"), ("out", "Outgoing")]),
            field(
                "proto",
                "Protocol",
                "select",
                value="tcp",
                options=[("tcp", "TCP"), ("udp", "UDP"), ("", "Any (outgoing, with an address)")],
            ),
            field("port", "Port", "number", minimum=1, maximum=65535, description="Needed for incoming rules"),
            field(
                "net",
                "Address or network",
                "text",
                placeholder="198.51.100.0/24",
                description="Optional for a port. For outgoing rules: the destination",
            ),
        ],
    )


def _rules_cards(app: App, config: Config) -> list[dict[str, object]]:
    fw = app.firewall
    confirmed = {r.rule_id for r in fw.confirmed}
    rows = [
        table_row(
            rule.rule_id,
            {
                "rule": cell(rule.label(), strong=True),
                "status": cell(
                    "Confirmed" if rule.rule_id in confirmed else "Waiting for confirmation",
                    tone="ok" if rule.rule_id in confirmed else "warn",
                ),
            },
            actions=[action("rule.remove", "Remove", {"id": rule.rule_id}, icon="mdi:delete")],
        )
        for rule in fw.active
    ]
    confirm_label = f"Confirm ({fw.seconds_left()} s left)" if fw.unconfirmed else "Confirm"
    card: dict[str, object] = {
        "id": "rules",
        "wide": True,
        "title": "Block rules",
        "icon": "mdi:shield-lock",
        "subtitle": "Rules live in their own firewall table and never change Home Assistant's or Docker's rules",
        "table": table([column("rule", "Rule"), column("status", "Status")], rows, empty="No block rules"),
        "actions": [
            _add_rule_action(config),
            action(
                "rules.confirm",
                confirm_label,
                disabled=not fw.unconfirmed,
                reason="Nothing to confirm",
                icon="mdi:check-circle",
            ),
            action(
                "rules.flush",
                "Remove all",
                disabled=not fw.active,
                reason="No rules",
                confirm="Remove every block rule?",
                danger=True,
                icon="mdi:delete-sweep",
            ),
        ],
    }
    if fw.unconfirmed:
        card["notice"] = notice(
            f"New rules are undone in {fw.seconds_left()} s unless you press Confirm. "
            "If a rule cut you off, wait: it removes itself.",
            "warn",
        )
    elif not config.enforce_rules:
        card["notice"] = notice("Rule enforcement is off: saved rules are not applied.", "ok")
    return [card]
