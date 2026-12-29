"""Sammelbearbeitung der Server, Client-Netze und Regeln (seit 3.46.0, Stufe 3).

Baustein und Ablauf: infraportal/bulkedit.py. Die
Felder eines Servers liegen in ``servers`` und gelten für das Firewall-Management und für
Server / Systeme gleich; beide Listen nutzen dieses Modul.

Netz und VLAN hängen an den Adressen, nicht am Server: Gesetzt werden
sie an jeder Adresse eines gewählten Servers, die im angegebenen Netz liegt. Ein Server ohne
solche Adresse wird übersprungen; so landet nie ein Netz an einer IP, die nicht hineinpasst.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from ..bulkedit import BulkField, Change, Item, Row
from ..db import Database, to_db_timestamp, utc_now
from ..fielderrors import FormError
from ..team_term import TERM
from .models import NET_LOCKED, RuleMatch, ServerAddress, ServerRecord, net_locked

NETWORK = "network"
OWNER = "owner"
TENANTS = "tenants"
SERVER_ONLY = ("team", "environment", "products", "applications", NETWORK)
"""Felder, die ein Client-Netz nicht hat."""
_COLUMNS = {"team", "environment", "products", "applications", TENANTS, OWNER}

Choices = Callable[[str], Sequence[str]]
"""Vorschläge je Feld der gemeinsamen Vorschlagsliste (team, environment, products …)."""


def server_fields(choices: Choices, *, client_nets: bool = True) -> tuple[BulkField, ...]:
    """Felder der Serverliste; ``client_nets``: Die Liste zeigt auch Client-Netze (Besitzer)."""
    fields = [
        BulkField("team", TERM.one, required=True, team=True, choices=lambda: choices("team")),
        BulkField("environment", "Umgebung", choices=lambda: choices("environment")),
        BulkField(TENANTS, "Mandant", multi=True, choices=lambda: choices("tenants")),
        BulkField(
            "applications", "Anwendungen", multi=True, choices=lambda: choices("applications")
        ),
        BulkField("products", "Produkte", multi=True, choices=lambda: choices("products")),
        BulkField(
            NETWORK,
            "Netz und VLAN",
            hint="z. B. 10.1.2.0/24 VLAN 12; gilt für jede Adresse in diesem Netz, ohne VLAN bleibt"
            " es, wie es ist",
        ),
    ]
    if client_nets:
        fields.append(
            BulkField(OWNER, "Verantwortlich (Client-Netz)", choices=lambda: choices("owner"))
        )
    return tuple(fields)


def net_fields(choices: Choices) -> tuple[BulkField, ...]:
    """Felder der Client-Netze: Die Server bearbeitet dann die Übersicht in Server / Systeme."""
    return tuple(field for field in server_fields(choices) if field.key not in SERVER_ONLY)


def rule_fields(choices: Choices) -> tuple[BulkField, ...]:
    return (BulkField(TENANTS, "Mandant", multi=True, choices=lambda: choices("tenants")),)


@dataclass(frozen=True)
class NetworkVlan:
    network: ipaddress.IPv4Network | ipaddress.IPv6Network
    vlan: int | None

    @property
    def text(self) -> str:
        return str(self.network)

    def label(self, address: ServerAddress) -> str:
        vlan = self.vlan if self.vlan is not None else address.vlan
        return _label(address.ip_address, self.text, vlan)


def _label(ip: str, network: str, vlan: int | None) -> str:
    parts = [ip, network or "kein Netz"]
    if vlan is not None:
        parts.append(f"VLAN {vlan}")
    return " · ".join(parts)


def parse_network(value: str) -> NetworkVlan:
    """„10.1.2.0/24“, „10.1.2.0/24 VLAN 12“ oder „10.1.2.0/24 12“; Fehler am Feld ``value``."""
    parts = value.replace(",", " ").split()
    if not parts or "/" not in parts[0]:
        raise FormError.one("value", "Bitte ein Netz mit Präfix angeben, z. B. 10.1.2.0/24")
    try:
        network = ipaddress.ip_network(parts[0], strict=False)
    except ValueError:
        raise FormError.one("value", f"„{parts[0]}“ ist kein gültiges Netz") from None
    rest = parts[1:]
    if rest and rest[0].casefold() == "vlan":
        rest = rest[1:]
    if not rest:
        return NetworkVlan(network, None)
    if (
        len(rest) > 1
        or not (rest[0].isascii() and rest[0].isdigit())
        or not 1 <= int(rest[0]) <= 4094
    ):
        raise FormError.one("value", "Das VLAN ist eine Zahl von 1 bis 4094")
    return NetworkVlan(network, int(rest[0]))


def _inside(address: ServerAddress, target: NetworkVlan) -> bool:
    try:
        ip = ipaddress.ip_address(address.ip_address)
    except ValueError:
        return False
    return ip.version == target.network.version and ip in target.network


def check(change: Change) -> None:
    if change.field.key == NETWORK:
        parse_network(change.value)


def server_item(change: Change, server: ServerRecord, name: str = "") -> Item:
    """Ein Server oder Client-Netz der Auswahl; ``name`` überschreibt den Namen (Systeme)."""
    label = name or server.name
    key = change.field.key
    if net_locked(server):  # seit 4.7.0
        return Item(server.id, label, "", NET_LOCKED)
    if server.is_client_net and key in SERVER_ONLY:
        return Item(server.id, label, "", "Client-Netz ohne dieses Feld")
    if key == OWNER:
        if not server.is_client_net:
            return Item(server.id, label, "", "nur für Client-Netze")
        return Item(server.id, label, server.owner)
    if key == TENANTS:
        return Item(server.id, label, server.net_tenants)
    if key == NETWORK:
        target = parse_network(change.value)
        inside = [a for a in server.addresses if _inside(a, target)]
        if not inside:
            return Item(server.id, label, "", f"keine Adresse in {target.text}")
        old = "; ".join(_label(a.ip_address, a.network, a.vlan) for a in inside)
        new = "; ".join(target.label(a) for a in inside)
        return Item(server.id, label, old, new=new)
    return Item(server.id, label, str(getattr(server, key)))


def write_servers(
    database: Database, change: Change, rows: list[Row], servers: dict[int, ServerRecord]
) -> None:
    """Die Zeilen, die sich ändern, in einer Transaktion; ``servers`` nach Nummer."""
    now = to_db_timestamp(utc_now())
    key = change.field.key
    with database.transaction() as conn:
        if key == NETWORK:
            target = parse_network(change.value)
            for row in rows:
                for address in servers[row.id].addresses:
                    if _inside(address, target):
                        vlan = target.vlan if target.vlan is not None else address.vlan
                        conn.execute(
                            "UPDATE server_addresses SET network = ?, vlan = ? WHERE id = ?",
                            (target.text, vlan, address.id),
                        )
                conn.execute("UPDATE servers SET updated_at = ? WHERE id = ?", (now, row.id))
            return
        if key not in _COLUMNS:
            raise ValueError(f"Feld {key} ist nicht für die Sammelbearbeitung freigegeben")
        conn.executemany(
            f"UPDATE servers SET {key} = ?, updated_at = ? WHERE id = ?",  # noqa: S608 - Spalte aus _COLUMNS
            [(row.new, now, row.id) for row in rows],
        )


def rule_name(match: RuleMatch) -> str:
    rule = match.rule
    return f"{match.server.name}: {rule.protocol.title} {rule.ports} {rule.peer}"


def rule_item(change: Change, match: RuleMatch) -> Item:
    if net_locked(match.server):  # seit 4.7.0
        return Item(match.rule.id, rule_name(match), "", NET_LOCKED)
    return Item(match.rule.id, rule_name(match), match.rule.tenants)


def write_rules(database: Database, change: Change, rows: list[Row]) -> None:
    now = to_db_timestamp(utc_now())
    with database.transaction() as conn:
        conn.executemany(
            "UPDATE firewall_rules SET tenants = ?, updated_at = ? WHERE id = ?",
            [(row.new, now, row.id) for row in rows],
        )
