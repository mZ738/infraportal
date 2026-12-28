"""Prüfung und Normalisierung der Formulareingaben (Server und Firewall-Regeln).

Alle Funktionen sind frei von Seiteneffekten; Fehler werden als ValueError mit einer für
Benutzer verständlichen Meldung gemeldet.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from urllib.parse import urlsplit

from .. import teamscope
from ..fielderrors import Collector
from ..lists import normalize_list
from ..team_term import TERM

# Beschriftung des Servernamens, einheitlich mit certinv (Feld "system").
SERVER_TITLE = "Server / System"
KIND_SERVER = "server"
KIND_CLIENT_NET = "client_net"
"""Art eines Eintrags im Firewall-Management (seit 3.37.0): Server oder Client-Netz."""

# Ein FQDN (seit 1.33.0, hostnames.py).
MAX_NAME_LENGTH = 253
MAX_FIELD_LENGTH = 200
# Wie certinv (Notizen).
MAX_NOTES_LENGTH = 20_000
MAX_SEARCH_LENGTH = 200
MAX_TICKET_REFERENCE_LENGTH = 50
MAX_URL_LENGTH = 2_000

# Maximale Länge einer IP- bzw. Netzangabe in Textform (IPv6 mit Präfix: 43 Zeichen).
_MAX_ADDRESS_INPUT = 64
MAX_PEER_TEXT = 100
"""Länge eines Gegenstücks als Freitext (seit 3.33.0), wenn IP oder Netz unbekannt sind."""
# [0-9] statt \d: \d akzeptiert auch andere Ziffernsysteme (z. B. arabisch-indische Ziffern).
_PORTS = re.compile(r"^([0-9]{1,5})(?:\s*-\s*([0-9]{1,5}))?$")
MAX_PORT_ITEMS = 50
# VLAN-IDs nach IEEE 802.1Q (0 und 4095 sind reserviert).
MIN_VLAN_ID = 1
MAX_VLAN_ID = 4094


class ServerRole(StrEnum):
    """Rolle des Servers in einer Regel; das Gegenstück hat jeweils die andere."""

    SOURCE = "source"
    DESTINATION = "destination"

    # `title` verdeckt als Property die Methode `str.title`. Gewollt: Vorlagen und Aufrufer lesen
    # `.title` als Anzeigetext; ein anderer Name wäre ein Umbau quer durch die Anwendung.
    @property
    def title(self) -> str:  # pyright: ignore[reportIncompatibleMethodOverride]
        return "Quelle" if self is ServerRole.SOURCE else "Ziel"

    @property
    def opposite(self) -> ServerRole:
        """Rolle des Gegenstücks."""
        return ServerRole.DESTINATION if self is ServerRole.SOURCE else ServerRole.SOURCE


class Protocol(StrEnum):
    TCP = "tcp"
    UDP = "udp"

    # Wie bei ServerRole: `title` ist hier der Anzeigetext, nicht `str.title`.
    @property
    def title(self) -> str:  # pyright: ignore[reportIncompatibleMethodOverride]
        return self.value.upper()


def normalize_single_line(value: str, title: str, max_length: int = MAX_FIELD_LENGTH) -> str:
    single_line = " ".join(value.split())
    if len(single_line) > max_length:
        raise ValueError(f"{title} darf höchstens {max_length} Zeichen lang sein")
    return single_line


def normalize_multiline(value: str, title: str, max_length: int = MAX_NOTES_LENGTH) -> str:
    cleaned = value.replace("\r\n", "\n").replace("\r", "\n").strip()
    if len(cleaned) > max_length:
        raise ValueError(f"{title}: höchstens {max_length} Zeichen erlaubt")
    return cleaned


def parse_form_url(value: str, title: str = "Formular-Link") -> str:
    """Optionaler absoluter http(s)-Link; andere Schemata (javascript:, file: …) sind verboten."""
    cleaned = value.strip()
    if not cleaned:
        return ""
    if len(cleaned) > MAX_URL_LENGTH:
        raise ValueError(f"{title} darf höchstens {MAX_URL_LENGTH} Zeichen lang sein")
    if any(char.isspace() or ord(char) < 0x20 or ord(char) == 0x7F for char in cleaned):
        raise ValueError(f"{title} darf keine Leer- oder Steuerzeichen enthalten")
    try:
        parts = urlsplit(cleaned)
    except ValueError:
        raise ValueError(f"{title} ist keine gültige Adresse") from None
    if parts.scheme.lower() not in {"http", "https"} or not parts.hostname:
        raise ValueError(f"{title} muss mit http:// oder https:// beginnen")
    return cleaned


def _address_input(value: str, title: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{title} ist erforderlich")
    if len(cleaned) > _MAX_ADDRESS_INPUT:
        raise ValueError(f"{title} ist zu lang")
    # Zonen-IDs (fe80::1%eth0) sind hostlokal und in Firewall-Regeln nicht sinnvoll.
    if "%" in cleaned:
        raise ValueError(f"{title}: Zonen-IDs (%…) werden nicht unterstützt")
    return cleaned


def parse_ip_address(value: str, title: str = "IP-Adresse") -> str:
    """Einzelne IPv4-/IPv6-Adresse in kanonischer Schreibweise."""
    cleaned = _address_input(value, title)
    try:
        return str(ipaddress.ip_address(cleaned))
    except ValueError:
        raise ValueError(f"{title}: {cleaned} ist keine gültige IP-Adresse") from None


def parse_network(value: str, title: str = "Netz") -> str:
    """Netz in CIDR-Schreibweise (z. B. 10.0.0.0/24); Hostbits dürfen nicht gesetzt sein."""
    cleaned = _address_input(value, title)
    if "/" not in cleaned:
        raise ValueError(f"{title}: bitte in CIDR-Schreibweise angeben, z. B. 10.0.0.0/24")
    try:
        return str(ipaddress.ip_network(cleaned, strict=True))
    except ValueError:
        pass
    try:
        suggestion = ipaddress.ip_network(cleaned, strict=False)
    except ValueError:
        raise ValueError(f"{title}: {cleaned} ist kein gültiges Netz") from None
    raise ValueError(f"{title}: {cleaned} hat gesetzte Hostbits, gemeint ist {suggestion}?")


def parse_peer(value: str, title: str = "Gegenstück") -> str:
    """IP-Adresse oder Netz; ein Netz mit nur einer Adresse (/32, /128) wird zur Adresse."""
    cleaned = _address_input(value, title)
    if "/" not in cleaned:
        return parse_ip_address(cleaned, title)
    network = ipaddress.ip_network(parse_network(cleaned, title))
    if network.num_addresses == 1:
        return str(network.network_address)
    return str(network)


def is_address(value: str) -> bool:
    """Ist ein Gegenstück eine IP-Adresse oder ein Netz? Sonst ist es Freitext (seit 3.33.0)."""
    try:
        ipaddress.ip_network(value, strict=False)
    except ValueError:
        return False
    return True


def parse_peer_text(value: str, title: str = "Gegenstück") -> str:
    """Gegenstück als Freitext, wenn IP oder Netz unbekannt sind, z. B. der Name des Netzes.

    Eine Adresse oder ein Netz wird hier abgelehnt: Sonst stünde eine Regel als „unbekannt“ da,
    die keine ist, und fehlte in der Suche nach Netzen.
    """
    cleaned = normalize_single_line(value, title, MAX_PEER_TEXT)
    if not cleaned:
        raise ValueError(f"{title}: bitte beschreiben, z. B. mit dem Namen des Netzes")
    if is_address(cleaned):
        raise ValueError(
            f"{title}: {cleaned} ist eine IP-Adresse oder ein Netz;"
            " bitte den Haken „IP oder Netz unbekannt“ entfernen"
        )
    return cleaned


def parse_search_network(term: str) -> ipaddress.IPv4Network | ipaddress.IPv6Network | None:
    """Suchbegriff als IP-Adresse oder Netz; None, wenn er keins von beiden ist (Textsuche).

    Großzügiger als parse_network: gesetzte Hostbits werden ignoriert (10.0.20.7/24 sucht im
    Netz 10.0.20.0/24), eine einzelne Adresse wird zum Netz mit genau dieser Adresse.
    """
    cleaned = term.strip()
    if not cleaned or len(cleaned) > _MAX_ADDRESS_INPUT or "%" in cleaned:
        return None
    try:
        return ipaddress.ip_network(cleaned, strict=False)
    except ValueError:
        return None


def format_network(network: ipaddress.IPv4Network | ipaddress.IPv6Network) -> str:
    """Netz mit nur einer Adresse als einfache Adresse, sonst in CIDR-Schreibweise."""
    if network.num_addresses == 1:
        return str(network.network_address)
    return str(network)


def ip_version(address_or_network: str) -> int:
    """IP-Version eines bereits normalisierten Werts (Adresse oder Netz)."""
    if "/" in address_or_network:
        return ipaddress.ip_network(address_or_network).version
    return ipaddress.ip_address(address_or_network).version


def _parse_port_item(item: str) -> tuple[int, int]:
    match = _PORTS.match(item)
    if match is None:
        raise ValueError(
            "Port: bitte Zahlen (z. B. 443), Bereiche (z. B. 8000-8100) oder eine Liste "
            "mit Komma (z. B. 22, 443, 8000-8100)"
        )
    first = int(match.group(1))
    last = int(match.group(2)) if match.group(2) is not None else first
    for port in (first, last):
        if not 1 <= port <= 65535:
            raise ValueError("Port muss zwischen 1 und 65535 liegen")
    if last < first:
        raise ValueError("Port-Bereich: der erste Port muss kleiner als der zweite sein")
    return first, last


def parse_ports(value: str) -> tuple[tuple[int, int], ...]:
    """Ports, Bereiche oder eine Liste davon ("22, 443, 8000-8100"); liefert sortierte (von, bis).

    Überlappende und direkt benachbarte Angaben werden zusammengefasst, damit dieselben Ports immer
    gleich gespeichert werden.
    """
    items = [item.strip() for item in value.replace(";", ",").split(",")]
    items = [item for item in items if item]
    if not items:
        raise ValueError("Port ist erforderlich")
    if len(items) > MAX_PORT_ITEMS:
        raise ValueError(f"Port: höchstens {MAX_PORT_ITEMS} Angaben je Regel")
    merged: list[tuple[int, int]] = []
    for first, last in sorted(_parse_port_item(item) for item in items):
        if merged and first <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(merged[-1][1], last))
        else:
            merged.append((first, last))
    return tuple(merged)


def format_port_list(ranges: Iterable[tuple[int, int]]) -> str:
    return ", ".join(format_ports(first, last) for first, last in ranges)


def parse_vlan(value: str) -> int | None:
    """Optionale VLAN-ID (1-4094); leer bedeutet kein VLAN."""
    cleaned = value.strip()
    if not cleaned:
        return None
    if not cleaned.isascii() or not cleaned.isdigit() or len(cleaned) > 4:
        raise ValueError(f"VLAN: bitte eine Zahl von {MIN_VLAN_ID} bis {MAX_VLAN_ID} angeben")
    vlan = int(cleaned)
    if not MIN_VLAN_ID <= vlan <= MAX_VLAN_ID:
        raise ValueError(f"VLAN muss zwischen {MIN_VLAN_ID} und {MAX_VLAN_ID} liegen")
    return vlan


def format_ports(port_from: int, port_to: int) -> str:
    return str(port_from) if port_from == port_to else f"{port_from}-{port_to}"


@dataclass(frozen=True)
class AddressInput:
    """Eine weitere Adresse eines Servers (seit 1.27.0); id leer = neu."""

    id: str = ""
    ip_address: str = ""
    network: str = ""
    vlan: str = ""

    FIELDS = ("id", "ip_address", "network", "vlan")

    @property
    def is_blank(self) -> bool:
        return not (self.ip_address.strip() or self.network.strip() or self.vlan.strip())

    @property
    def id_value(self) -> int | None:
        ok = self.id.isascii() and self.id.isdigit() and len(self.id) < 10
        return int(self.id) if ok else None


@dataclass(frozen=True)
class ServerAddressValue:
    """Eine geprüfte Adresse: id (None = neu), IP, Netz ('' = keins), VLAN."""

    id: int | None
    ip_address: str
    network: str
    vlan: int | None


def _check_address(
    errors: Collector, prefix: str, ip_raw: str, network_raw: str, vlan_raw: str
) -> tuple[str, str, int | None]:
    """IP, Netz und VLAN einer Adresse; Fehler unter prefix + Feldname."""
    ip_address = network = ""
    vlan: int | None = None
    with errors.field(prefix + "ip_address"):
        ip_address = parse_ip_address(ip_raw)
    if network_raw.strip():
        with errors.field(prefix + "network"):
            network = parse_network(network_raw)
            if ip_address:
                parsed_network = ipaddress.ip_network(network)
                parsed_ip = ipaddress.ip_address(ip_address)
                if parsed_ip.version != parsed_network.version:
                    raise ValueError("IP-Adresse und Netz müssen dieselbe IP-Version haben")
                if parsed_ip not in parsed_network:
                    raise ValueError(f"Die IP-Adresse {ip_address} liegt nicht im Netz {network}")
    with errors.field(prefix + "vlan"):
        vlan = parse_vlan(vlan_raw)
    return ip_address, network, vlan


@dataclass(frozen=True)
class ServerInput:
    """Formularwerte eines Servers; nach validated() normalisiert.

    ip_address/network/vlan sind die erste Adresse; weitere stehen in ``more`` (seit 1.27.0).
    Netz und VLAN sind optional (leere Zeichenkette = nicht angegeben).
    """

    name: str = ""
    ip_address: str = ""
    network: str = ""
    vlan: str = ""
    products: str = ""
    applications: str = ""
    team: str = ""
    environment: str = ""
    """Test, Entwicklung, Produktion … (seit 2.6.0, Vorschlagsliste Umgebung)."""
    description: str = ""
    address_id: str = ""
    more: tuple[AddressInput, ...] = ()
    tenants: str = ""
    """Mandanten des Servers, mehrere mit Komma (seit 3.42.0, Vorschlagsliste Mandant)."""

    FIELDS = (
        "name",
        "ip_address",
        "network",
        "vlan",
        "products",
        "applications",
        "team",
        "environment",
        "description",
        "address_id",
        "tenants",
    )

    @classmethod
    def from_form(cls, raw: Mapping[str, str], more: tuple[AddressInput, ...] = ()) -> ServerInput:
        """Unverändert (für die erneute Anzeige nach einem Fehler)."""
        return cls(**{name: raw.get(name, "") for name in cls.FIELDS}, more=more)

    @property
    def addresses(self) -> tuple[ServerAddressValue, ...]:
        """Alle Adressen in Reihenfolge; nur nach validated() verlässlich (leere fallen weg)."""
        first = ServerAddressValue(
            AddressInput(id=self.address_id).id_value,
            self.ip_address,
            self.network,
            int(self.vlan) if self.vlan else None,
        )
        rest = tuple(
            ServerAddressValue(a.id_value, a.ip_address, a.network, int(a.vlan) if a.vlan else None)
            for a in self.more
            if not a.is_blank
        )
        return (first, *rest)

    def validated(self, *, require_team: bool = False) -> ServerInput:
        """Prüft alle Felder; ``require_team`` setzt das Serverformular (seit 3.45.0).

        Eingeschränkte Benutzer sehen nur Server ihrer Sachgebiete. Bestand ohne Sachgebiet bleibt
        gültig,
        bis ihn jemand bearbeitet; die Verwaltung listet ihn unter „Sachgebiet fehlt“.
        """
        # Alle Felder prüfen, damit die Fehlerübersicht jeden Fehler auf einmal nennt.
        errors = Collector()
        name = team = environment = description = products = applications = tenants = ""
        with errors.field("name"):
            name = normalize_single_line(self.name, SERVER_TITLE, MAX_NAME_LENGTH)
            if not name:
                raise ValueError(f"{SERVER_TITLE} ist erforderlich")
        ip_address, network, vlan = _check_address(
            errors, "", self.ip_address, self.network, self.vlan
        )
        seen = {ip_address} if ip_address else set()
        more: list[AddressInput] = []
        for index, extra in enumerate(self.more):
            if extra.is_blank:
                # Leere Zeile: neu = ignoriert, vorhandene = entfernt (das Repository prüft Regeln).
                # Platzhalter behalten, damit die Nummern der Zeilen zu den Feldern passen.
                more.append(AddressInput(id="" if extra.id_value is None else str(extra.id_value)))
                continue
            prefix = f"addr-{index}-"
            ip, net, vl = _check_address(
                errors, prefix, extra.ip_address, extra.network, extra.vlan
            )
            if ip and ip in seen:
                with errors.field(prefix + "ip_address"):
                    raise ValueError(f"Die IP-Adresse {ip} ist bei diesem Server schon eingetragen")
            seen.add(ip)
            more.append(
                AddressInput(
                    id="" if extra.id_value is None else str(extra.id_value),
                    ip_address=ip,
                    network=net,
                    vlan="" if vl is None else str(vl),
                )
            )
        with errors.field("products"):
            products = normalize_list(self.products, "Produkte")
        with errors.field("applications"):
            applications = normalize_list(self.applications, "Anwendung")
        with errors.field("team"):
            team = normalize_single_line(self.team, TERM.one)
            if require_team and not team:
                raise ValueError(f"Bitte das {TERM.one} angeben.")
            teamscope.check_allowed(team)
        with errors.field("environment"):
            environment = normalize_single_line(self.environment, "Umgebung")
        with errors.field("tenants"):
            tenants = normalize_list(self.tenants, "Mandant")
        with errors.field("description"):
            description = normalize_multiline(self.description, "Notizen")
        errors.raise_if_any()
        return ServerInput(
            name=name,
            ip_address=ip_address,
            network=network,
            vlan="" if vlan is None else str(vlan),
            products=products,
            applications=applications,
            team=team,
            environment=environment,
            description=description,
            address_id="" if AddressInput(id=self.address_id).id_value is None else self.address_id,
            more=tuple(more),
            tenants=tenants,
        )

    @property
    def vlan_id(self) -> int | None:
        """VLAN als Zahl; nur nach validated() verlässlich."""
        return int(self.vlan) if self.vlan else None


@dataclass(frozen=True)
class RuleInput:
    """Formularwerte einer Firewall-Regel (Ports als Text, z. B. "443" oder "8000-8100")."""

    server_role: str = ServerRole.DESTINATION.value
    peer: str = ""
    protocol: str = Protocol.TCP.value
    ports: str = ""
    tenants: str = ""
    ticket_reference: str = ""
    form_url: str = ""
    description: str = ""
    address: str = ""
    """Kennung der Server-Adresse (seit 1.27.0); leer = erste Adresse."""
    peer_unknown: str = ""
    """„1“: IP oder Netz des Gegenstücks sind unbekannt, ``peer`` ist Freitext (seit 3.33.0)."""

    FIELDS = (
        "address",
        "server_role",
        "peer",
        "peer_unknown",
        "protocol",
        "ports",
        "tenants",
        "ticket_reference",
        "form_url",
        "description",
    )

    @classmethod
    def from_form(cls, raw: Mapping[str, str]) -> RuleInput:
        return cls(**{name: raw.get(name, "") for name in cls.FIELDS})

    def validated(self, server_ip: str, address_id: int | None = None) -> ValidRule:
        """Prüft die Regel im Kontext der Server-Adresse (gleiche IP-Version, nicht die Adresse
        selbst). address_id: gewählte Adresse; None = erste Adresse des Servers.

        Fehler tragen den Feldnamen (FormError); die Oberfläche zeigt sie am Feld.
        """
        errors = Collector()
        role, protocol = ServerRole.DESTINATION, Protocol.TCP
        peer = ports = tenants = ticket_reference = form_url = description = ""
        ranges: tuple[tuple[int, int], ...] = ()
        with errors.field("server_role"):
            try:
                role = ServerRole(self.server_role)
            except ValueError:
                raise ValueError("Bitte angeben, ob der Server Quelle oder Ziel ist") from None
        with errors.field("protocol"):
            try:
                protocol = Protocol(self.protocol)
            except ValueError:
                raise ValueError("Protokoll muss TCP oder UDP sein") from None
        with errors.field("peer"):
            if self.peer_unknown == "1":
                # Ohne Adresse gibt es nichts zu vergleichen: weder IP-Version noch Server.
                peer = parse_peer_text(self.peer)
            else:
                try:
                    peer = parse_peer(self.peer)
                except ValueError as exc:
                    # Wer einen Namen statt einer Adresse eintippt, soll den Schalter finden.
                    raise ValueError(
                        f"{exc}. Sind IP und Netz unbekannt, den Haken"
                        " „IP oder Netz unbekannt“ setzen"
                    ) from None
                if not is_address(server_ip):
                    pass  # Client-Netz ohne bekannten Bereich (seit 3.37.0): nichts zu vergleichen
                elif ip_version(peer) != ip_version(server_ip):
                    raise ValueError(
                        f"Gegenstück {peer} hat eine andere IP-Version als der Server ({server_ip})"
                    )
                if peer == server_ip:
                    raise ValueError(
                        "Das Gegenstück darf nicht die IP-Adresse des Servers selbst sein"
                    )
        with errors.field("ports"):
            ranges = parse_ports(self.ports)
            ports = format_port_list(ranges)
        with errors.field("tenants"):
            tenants = normalize_list(self.tenants, "Mandant")
        with errors.field("ticket_reference"):
            ticket_reference = normalize_single_line(
                self.ticket_reference, "Ticket-Nr.", MAX_TICKET_REFERENCE_LENGTH
            )
        with errors.field("form_url"):
            form_url = parse_form_url(self.form_url)
        with errors.field("description"):
            description = normalize_single_line(self.description, "Zweck")
        errors.raise_if_any()
        return ValidRule(
            address_id=address_id,
            server_role=role,
            peer=peer,
            protocol=protocol,
            ports=ports,
            port_first=ranges[0][0],
            tenants=tenants,
            ticket_reference=ticket_reference,
            form_url=form_url,
            description=description,
        )


@dataclass(frozen=True)
class ValidRule:
    server_role: ServerRole
    peer: str
    protocol: Protocol
    ports: str
    port_first: int
    description: str
    tenants: str = ""
    ticket_reference: str = ""
    form_url: str = ""
    address_id: int | None = None
    """Adresse des Servers; None = erste (Repository löst auf)."""


@dataclass(frozen=True)
class ClientNetInput:
    """Formularwerte eines Client-Netzes (seit 3.37.0); nach validated() normalisiert.

    Ein Netz, für das Freischaltungen gelten, dessen Bereich aber oft niemand kennt. ``address``
    ist leer, eine IP oder ein Netz in CIDR-Schreibweise.
    """

    name: str = ""
    address: str = ""
    net_type: str = ""
    owner: str = ""
    tenants: str = ""
    description: str = ""

    FIELDS = ("name", "address", "net_type", "owner", "tenants", "description")

    @classmethod
    def from_form(cls, raw: Mapping[str, str]) -> ClientNetInput:
        return cls(**{name: raw.get(name, "") for name in cls.FIELDS})

    def validated(self) -> ClientNetInput:
        errors = Collector()
        name = address = net_type = owner = tenants = description = ""
        with errors.field("name"):
            name = normalize_single_line(self.name, "Name", MAX_NAME_LENGTH)
            if not name:
                raise ValueError("Name ist erforderlich, z. B. „Clients Standort Nord“")
        with errors.field("address"):
            if self.address.strip():
                address = parse_peer(self.address, "IP oder Netz")
                if ipaddress.ip_network(address).network_address.is_unspecified:
                    raise ValueError(
                        "IP oder Netz: 0.0.0.0 bzw. :: steht für „alles“. Ist der Bereich"
                        " unbekannt, das Feld leer lassen"
                    )
        with errors.field("net_type"):
            net_type = normalize_single_line(self.net_type, "Art des Netzes")
        with errors.field("owner"):
            owner = normalize_single_line(self.owner, "Verantwortlich")
        with errors.field("tenants"):
            tenants = normalize_list(self.tenants, "Mandant")
        with errors.field("description"):
            description = normalize_multiline(self.description, "Notizen")
        errors.raise_if_any()
        return ClientNetInput(name, address, net_type, owner, tenants, description)
