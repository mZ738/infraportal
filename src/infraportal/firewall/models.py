"""Modelle und Fehler des Firewall-Managements: Server, Adressen, Regeln, Tickets.

Aus ``repository.py`` herausgelöst; dort steht der
Datenzugriff, hier stehen die Werte, die er liefert, und die Fehler, die er meldet.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from .. import teamscope
from ..db import to_db_timestamp
from ..lists import split_list
from .validation import (
    KIND_CLIENT_NET,
    KIND_SERVER,
    SERVER_TITLE,
    AddressInput,
    ClientNetInput,
    Protocol,
    RuleInput,
    ServerInput,
    ServerRole,
    ValidRule,
    is_address,
    parse_ports,
)


class DuplicateServerError(ValueError):
    def __init__(self, name: str) -> None:
        super().__init__(f"{SERVER_TITLE} „{name}“ existiert bereits")
        self.name = name
        """Seit 3.70.0: Das Formular verlinkt damit den vorhandenen Eintrag."""


def overlapping_rules(rules: Sequence[RuleRecord]) -> dict[int, tuple[RuleRecord, ...]]:
    """Regeln eines Servers, deren Ports sich überschneiden (seit 2.10.0): Regel → die anderen.

    Verglichen wird nur, was sonst gleich ist: Adresse des Servers, Richtung, Gegenstück und
    Protokoll. Die Prüfung „keine doppelte Regel“ greift nur bei gleicher Portliste; 443 neben
    400-500 fiel bisher nicht auf. Überschneidungen bleiben erlaubt (verschiedene Tickets,
    verschiedene Laufzeiten), die Seite des Servers zeigt sie nur an.
    """
    groups: dict[tuple[object, ...], list[RuleRecord]] = {}
    for rule in rules:
        key = (rule.address_id, rule.server_role, rule.peer, rule.protocol)
        groups.setdefault(key, []).append(rule)
    found: dict[int, list[RuleRecord]] = {}
    for group in groups.values():
        for index, first in enumerate(group):
            for second in group[index + 1 :]:
                if any(
                    low <= other_high and other_low <= high
                    for low, high in first.port_ranges
                    for other_low, other_high in second.port_ranges
                ):
                    found.setdefault(first.id, []).append(second)
                    found.setdefault(second.id, []).append(first)
    return {rule_id: tuple(others) for rule_id, others in found.items()}


class DuplicateRuleError(ValueError):
    def __init__(self) -> None:
        super().__init__("Diese Regel ist für den Server bereits vorhanden")


class RuleChangedError(ValueError):
    """Die Regel wurde seit dem Öffnen der Bearbeitung geändert oder gelöscht."""

    def __init__(self) -> None:
        super().__init__(
            "Diese Regel wurde inzwischen von jemand anderem geändert. Bitte neu öffnen."
        )


class RuleRowError(ValueError):
    """Beim gemeinsamen Speichern scheiterte eine Regel; ``index`` ist ihre Position."""

    def __init__(self, index: int, message: str, field: str = "") -> None:
        super().__init__(message)
        self.index = index
        self.field = field
        """Betroffenes Feld der Zeile für die Anzeige am Feld; leer = die ganze Regel."""


class IpVersionConflictError(ValueError):
    """Neue Server-IP passt nicht zur IP-Version vorhandener Regeln.

    field: betroffenes Formularfeld (seit 1.27.0 auch eine weitere Adresse, z. B.
    "addr-0-ip_address").
    """

    def __init__(self, message: str, field: str = "ip_address") -> None:
        super().__init__(message)
        self.field = field


@dataclass(frozen=True)
class ServerAddress:
    """Eine Adresse eines Servers mit eigenem Netz und VLAN (seit 1.27.0)."""

    id: int
    ip_address: str
    network: str
    vlan: int | None

    @property
    def label(self) -> str:
        parts = [self.ip_address]
        if self.network:
            parts.append(self.network)
        if self.vlan is not None:
            parts.append(f"VLAN {self.vlan}")
        return " · ".join(parts)


@dataclass(frozen=True)
class ServerRecord:
    id: int
    name: str
    ip_address: str
    network: str
    vlan: int | None
    products: str
    team: str
    description: str
    rule_count: int
    created_by: str | None
    created_at: datetime
    updated_at: datetime
    rule_tenants: str = ""
    """Mandanten aller Regeln des Servers (Filter Mandant, seit 1.27.0)."""
    addresses: tuple[ServerAddress, ...] = ()
    """Alle Adressen, die erste zuerst; ip_address/network/vlan sind die der ersten."""
    applications: str = ""
    """Was genau auf dem Server läuft, z. B. eine SAP-SID (seit 1.29.0)."""
    environment: str = ""
    """Test, Entwicklung, Produktion … (seit 2.6.0)."""
    kind: str = KIND_SERVER
    """Server oder Client-Netz (seit 3.37.0)."""
    net_type: str = ""
    """Client-Netz: Art des Netzes, z. B. VPN."""
    owner: str = ""
    """Client-Netz: wer es betreut oder anfragt."""
    net_tenants: str = ""
    """Mandanten des Servers bzw. Client-Netzes selbst (die Regeln haben eigene); Spalte
    ``servers.tenants``, für Server seit 3.42.0."""

    @property
    def is_client_net(self) -> bool:
        return self.kind == KIND_CLIENT_NET

    @property
    def net_known(self) -> bool:
        """Client-Netz: Ist der Bereich bekannt? Server haben immer eine Adresse."""
        return bool(self.ip_address)

    @property
    def own_label(self) -> str:
        """Die eigene Seite einer Regel: die Adresse, beim Client-Netz ohne Bereich der Name."""
        return self.ip_address or self.name

    def address(self, address_id: int | None) -> ServerAddress | None:
        """Adresse dieses Servers; None-Kennung = die erste."""
        if address_id is None:
            return self.addresses[0] if self.addresses else None
        return next((a for a in self.addresses if a.id == address_id), None)

    @property
    def ip_addresses(self) -> tuple[str, ...]:
        return tuple(a.ip_address for a in self.addresses) or (self.ip_address,)

    @property
    def vlans(self) -> tuple[int, ...]:
        return tuple(a.vlan for a in self.addresses if a.vlan is not None)

    @property
    def tenant_list(self) -> tuple[str, ...]:
        """Mandanten der Regeln und die eigenen des Servers bzw. Netzes (Filter Mandant)."""
        seen: dict[str, str] = {}
        for value in (*split_list(self.net_tenants), *split_list(self.rule_tenants)):
            seen.setdefault(value.casefold(), value)
        return tuple(seen.values())

    @property
    def net_tenant_list(self) -> tuple[str, ...]:
        return split_list(self.net_tenants)

    def as_net_input(self) -> ClientNetInput:
        return ClientNetInput(
            name=self.name,
            address=self.ip_address,
            net_type=self.net_type,
            owner=self.owner,
            tenants=self.net_tenants,
            description=self.description,
        )

    def as_input(self) -> ServerInput:
        first = self.addresses[0] if self.addresses else None
        return ServerInput(
            name=self.name,
            ip_address=self.ip_address,
            network=self.network,
            vlan="" if self.vlan is None else str(self.vlan),
            products=self.products,
            applications=self.applications,
            team=self.team,
            environment=self.environment,
            description=self.description,
            tenants=self.net_tenants,
            address_id=str(first.id) if first else "",
            more=tuple(
                AddressInput(
                    id=str(a.id),
                    ip_address=a.ip_address,
                    network=a.network,
                    vlan="" if a.vlan is None else str(a.vlan),
                )
                for a in self.addresses[1:]
            ),
        )

    @property
    def product_list(self) -> tuple[str, ...]:
        return split_list(self.products)

    @property
    def application_list(self) -> tuple[str, ...]:
        return split_list(self.applications)


@dataclass(frozen=True)
class RuleRecord:
    id: int
    server_id: int
    server_role: ServerRole
    peer: str
    protocol: Protocol
    ports: str
    port_first: int
    description: str
    tenants: str
    ticket_reference: str
    form_url: str
    created_by: str | None
    created_at: datetime
    updated_at: datetime
    ticket_ids: tuple[int, ...] = ()
    """Tickets aus dem Portal, älteste zuerst; die Ticket-Nr. steht davon getrennt."""
    address_id: int | None = None
    server_ip: str = ""
    """Adresse des Servers, für die die Regel gilt (seit 1.27.0), mit Netz und VLAN."""
    server_network: str = ""
    server_vlan: int | None = None

    @property
    def port_ranges(self) -> tuple[tuple[int, int], ...]:
        return parse_ports(self.ports)

    @property
    def ticket_numbers(self) -> str:
        """Ticket-Nr. und Tickets aus dem Portal als Text (Export, Meldungen)."""
        parts = [self.ticket_reference] if self.ticket_reference else []
        parts.extend(str(number) for number in self.ticket_ids)
        return ", ".join(parts)

    @property
    def stamp(self) -> str:
        """Stand der Regel für die Prüfung auf gleichzeitige Änderungen."""
        return to_db_timestamp(self.updated_at)

    @property
    def tenant_list(self) -> tuple[str, ...]:
        return split_list(self.tenants)

    @property
    def peer_is_text(self) -> bool:
        """Gegenstück ist Freitext (seit 3.33.0): IP oder Netz waren beim Eintragen unbekannt."""
        return not is_address(self.peer)

    def as_input(self) -> RuleInput:
        return RuleInput(
            address="" if self.address_id is None else str(self.address_id),
            server_role=self.server_role.value,
            peer=self.peer,
            peer_unknown="1" if self.peer_is_text else "",
            protocol=self.protocol.value,
            ports=self.ports,
            tenants=self.tenants,
            ticket_reference=self.ticket_reference,
            form_url=self.form_url,
            description=self.description,
        )

    def source(self, server_ip: str = "") -> str:
        """Quelle; für den Server steht seit 1.27.0 die Adresse der Regel (server_ip als Ersatz)."""
        own = self.server_ip or server_ip
        return own if self.server_role is ServerRole.SOURCE else self.peer

    def destination(self, server_ip: str = "") -> str:
        own = self.server_ip or server_ip
        return self.peer if self.server_role is ServerRole.SOURCE else own


@dataclass(frozen=True)
class RuleMatch:
    """Regel zusammen mit ihrem Server (für Suche und Export über mehrere Server)."""

    server: ServerRecord
    rule: RuleRecord


@dataclass(frozen=True)
class SavedRule:
    """Ergebnis des gemeinsamen Speicherns: Stand davor (``None`` bei neuer Regel) und danach."""

    before: RuleRecord | None
    after: RuleRecord


@dataclass(frozen=True)
class RuleEdit:
    """Eine Zeile des Popups: ``rule_id`` ist leer bei einer neuen Regel."""

    rule: ValidRule
    rule_id: int | None = None
    stamp: str = ""


@dataclass(frozen=True)
class PendingTicket:
    """Ein Ticket, das noch nicht in Azure DevOps angelegt ist."""

    id: int
    server_id: int
    payload: dict
    created_at: datetime


@dataclass(frozen=True)
class ServerLink:
    id: int
    name: str


class AddressNotFoundError(ValueError):
    """Die gewählte Adresse gehört nicht (mehr) zum Server."""

    def __init__(self) -> None:
        super().__init__("Diese Adresse gehört nicht mehr zum Server. Bitte neu wählen.")


NET_LOCKED = "Client-Netz, ändern nur Benutzer ohne Einschränkung"


def nets_locked() -> bool:
    """Seit 4.7.0: Die Anfrage kommt von einem auf Sachgebiete Eingeschränkten. Er liest
    Client-Netze (``teamscope.CLIENT_NET``), legt aber keine an und ändert keine."""
    return teamscope.current() is not None


def net_locked(server: ServerRecord) -> bool:
    """Ein Client-Netz gehört keinem Sachgebiet: Netz, seine Regeln und Löschen ändern nur
    Benutzer ohne Einschränkung, wie bei der Standard-Software."""
    return server.is_client_net and nets_locked()
