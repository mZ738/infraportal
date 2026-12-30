"""Server / Systeme: Verbindungen zwischen Servern, soweit das Portal sie kennt.

Fünf Quellen werden zusammengeführt: Firewall-Regeln, Abhängigkeiten zwischen Diensten, „Hängt ab
von“ aus dem Monitoring, die Hosts der HANA-Datenbanken und von Hand gepflegte Verbindungen. Was
mehrere Quellen zwischen denselben zwei Enden in derselben Richtung nennen, ist eine Verbindung
mit mehreren Belegen. Eine Firewall-Regel belegt nur, dass etwas erlaubt ist, nicht, dass es
benutzt wird.

Ein Netz als Gegenstelle (Client-Netz oder CIDR) bleibt ein Ende; es wird nie auf die Server darin
aufgelöst.

Die Server mit Adressen, Team und Produkten sowie die Regeln führt das Firewall-Management; die
Oberfläche übergibt sie als :class:`ConnectionSources` (``web/akte_bridge.py``).

**Einschränkung auf Teams:** Gelesen wird ohne Einschränkung, gezeigt nur, was einen sichtbaren
Server berührt. Das andere Ende steht dann mit Namen da (``Party.foreign``), ohne Link und ohne
die Namen seiner Dienste. Regeln erscheinen nur, wenn der Benutzer sie im Firewall-Management
sieht; der Abgleich rechnet trotzdem mit allen, sonst hieße es fälschlich „Keine Regel“.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass, field

from .. import teamscope
from ..db import Database
from ..hostnames import short_name
from ..saphosts import SapHost
from .connection_check import CHECK_MISSING, CHECK_OK, CHECK_UNKNOWN, Address, RuleBook
from .connection_store import ConnectionEntry, ConnectionStore

KIND_SERVER = "server"
KIND_NET = "net"
KIND_RANGE = "range"
KIND_ADDRESS = "address"
KIND_OTHER = "other"
KIND_SAP = "sap"
KIND_TITLES = {
    KIND_SERVER: "Server",
    KIND_NET: "Client-Netz",
    KIND_RANGE: "Netz",
    KIND_ADDRESS: "Adresse",
    KIND_OTHER: "Fremdsystem",
    KIND_SAP: "SAP-System",
}

SOURCE_RULE = "rule"
SOURCE_SERVICE = "service"
SOURCE_PARENT = "parent"
SOURCE_SAP = "sap"
SOURCE_MANUAL = "manual"
SOURCE_TITLES = {
    SOURCE_RULE: "Firewall-Regel (erlaubt)",
    SOURCE_SERVICE: "Dienst-Abhängigkeit",
    SOURCE_PARENT: "Hängt ab von",
    SOURCE_SAP: "HANA-Datenbank",
    SOURCE_MANUAL: "von Hand",
}
CHECK_TITLES = {
    CHECK_MISSING: "Keine Regel dokumentiert",
    CHECK_UNKNOWN: "nicht prüfbar",
    CHECK_OK: "Regel dokumentiert",
    "": "",
}


@dataclass(frozen=True, slots=True)
class StockServer:
    """Ein Server oder Client-Netz mit seinen Stammdaten."""

    id: int
    system_id: int | None
    name: str
    client_net: bool = False
    team: str = ""
    environment: str = ""
    products: tuple[str, ...] = ()
    tenants: tuple[str, ...] = ()
    addresses: tuple[Address, ...] = ()
    """(Adresse, Netz); beim Client-Netz sein Bereich, wenn er bekannt ist."""


@dataclass(frozen=True, slots=True)
class StockRule:
    """Eine Firewall-Regel; ``peer_id`` ist der Server oder das Client-Netz der Gegenstelle."""

    id: int
    server_id: int
    outbound: bool
    """Der Server der Regel ist die Quelle."""
    address: str
    peer: str
    peer_id: int | None
    protocol: str
    ports: str
    description: str = ""


@dataclass(frozen=True)
class ConnectionSources:
    """Was das Firewall-Management beiträgt."""

    read: Callable[[bool], tuple[Sequence[StockServer], Sequence[StockRule]]] = lambda rules: (
        (),
        (),
    )
    """Server und Client-Netze nach Namen; mit True auch die Regeln."""
    has_rules: bool = False
    """Ob die Anwendung läuft; ohne sie zählen nur die Stammdaten."""
    visible_rules: Callable[[], Collection[int]] = frozenset
    """Nummern der Regeln, die der eingeschränkte Benutzer dort sieht."""


@dataclass(frozen=True, slots=True)
class Party:
    """Ein Ende einer Verbindung."""

    key: str
    kind: str
    name: str
    system_id: int | None = None
    net_id: int | None = None
    """Nummer des Client-Netzes im Firewall-Management."""
    value: str = ""
    """Bereich oder Adresse, soweit bekannt."""
    foreign: bool = False
    """Server eines anderen Teams: nur der Name, ohne Link."""

    @property
    def kind_title(self) -> str:
        return KIND_TITLES[self.kind]

    @property
    def is_net(self) -> bool:
        return self.kind in (KIND_NET, KIND_RANGE)


@dataclass(frozen=True, slots=True)
class Evidence:
    """Woher das Portal die Verbindung kennt."""

    source: str
    text: str = ""
    protocol: str = ""
    ports: str = ""
    server_id: int | None = None
    """Server der Regel im Firewall-Management."""
    rule_id: int | None = None
    entry_id: int | None = None
    """Von Hand gepflegte Verbindung, die der Benutzer ändern darf."""

    @property
    def title(self) -> str:
        return SOURCE_TITLES[self.source]

    @property
    def service(self) -> str:
        """Protokoll und Ports, etwa „TCP 443“."""
        return f"{self.protocol.upper()} {self.ports}".strip()


@dataclass(slots=True)
class Connection:
    source: Party
    target: Party
    evidence: list[Evidence] = field(default_factory=list)
    check: str = ""
    """Ergebnis des Abgleichs mit den Regeln; leer = nichts abzugleichen."""

    @property
    def key(self) -> tuple[str, str]:
        return (self.source.key, self.target.key)

    @property
    def missing(self) -> bool:
        return self.check == CHECK_MISSING

    @property
    def check_title(self) -> str:
        return CHECK_TITLES[self.check]

    @property
    def source_titles(self) -> list[str]:
        """Die Quellen ohne Dopplung, in fester Reihenfolge."""
        found = {item.source for item in self.evidence}
        return [title for key, title in SOURCE_TITLES.items() if key in found]

    def other(self, key: str) -> Party:
        return self.target if self.source.key == key else self.source


@dataclass
class Network:
    """Alle Verbindungen, die der Benutzer sehen darf, und seine Server."""

    connections: list[Connection] = field(default_factory=list)
    parties: dict[str, Party] = field(default_factory=dict)
    servers: dict[str, StockServer] = field(default_factory=dict)
    """Sichtbare Server je Kennung, auch solche ohne Verbindung."""
    checked: bool = False
    """Ob mit den Regeln abgeglichen wurde (Zugang zum Firewall-Management)."""

    def of(self, key: str) -> list[Connection]:
        return [item for item in self.connections if key in item.key]

    def servers_in(self, party: Party) -> list[Party]:
        """Bekannte Server in einem Netz, nach Namen; nur die sichtbaren."""
        if not party.is_net or not party.value:
            return []
        try:
            network = ipaddress.ip_network(party.value, strict=False)
        except ValueError:
            return []
        found = []
        for key, server in self.servers.items():
            for ip, _ in server.addresses:
                try:
                    inside = ipaddress.ip_address(ip) in network
                except ValueError:
                    continue
                if inside:
                    found.append(self.parties[key])
                    break
        return sorted(found, key=lambda item: item.name.casefold())


def server_key(system_id: int) -> str:
    return f"s{system_id}"


def free_party(value: str) -> Party:
    """Gegenstelle ohne Eintrag im Portal: Netz, Adresse oder freier Name."""
    try:
        network = ipaddress.ip_network(value, strict=False)
    except ValueError:
        return Party(f"t:{value.casefold()}", KIND_OTHER, value)
    kind = KIND_ADDRESS if network.num_addresses == 1 else KIND_RANGE
    return Party(f"p:{value}", kind, value, value=value)


@dataclass
class _Facts:
    systems: dict[int, str]
    parents: list[tuple[int, int]]
    requirements: list[tuple[int, str, int, str]]
    reported: dict[int, list[Address]]


def _read(database: Database) -> _Facts:
    with database.connect() as conn:
        systems = conn.execute("SELECT id, name, parent_id FROM systems").fetchall()
        requirements = conn.execute(
            "SELECT system_id, name, req_system_id, req_name FROM service_requirements"
            " WHERE system_id <> req_system_id"
            " ORDER BY name COLLATE NOCASE, req_name COLLATE NOCASE"
        ).fetchall()
        addresses = conn.execute(
            "SELECT system_id, ip_address, network FROM system_addresses"
            " ORDER BY system_id, position"
        ).fetchall()
    reported: dict[int, list[Address]] = {}
    for row in addresses:
        reported.setdefault(row["system_id"], []).append((row["ip_address"], row["network"]))
    return _Facts(
        {row["id"]: row["name"] for row in systems},
        [(row["id"], row["parent_id"]) for row in systems if row["parent_id"] is not None],
        [(row[0], row[1], row[2], row[3]) for row in requirements],
        reported,
    )


def _usable(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return not (ip.is_loopback or ip.is_link_local or ip.is_unspecified)


def check_addresses(entered: Sequence[Address], reported: Sequence[Address]) -> tuple[Address, ...]:
    """Adressen eines Servers für den Abgleich: die eingetragenen, ohne solche die gemeldeten.
    Fehlt das Netz einer eingetragenen Adresse, gilt das gemeldete derselben Adresse."""
    networks = dict(reported)
    chosen = entered or [item for item in reported if _usable(item[0])]
    return tuple((ip, network or networks.get(ip, "")) for ip, network in chosen)


class _Builder:
    def __init__(
        self,
        facts: _Facts,
        stock: Sequence[StockServer],
        visible: Collection[int] | None,
        only: int | None,
    ) -> None:
        self.facts = facts
        self.stock = {item.id: item for item in stock}
        self.by_system = {
            item.system_id: item
            for item in stock
            if item.system_id is not None and not item.client_net
        }
        self.visible = visible
        self.only = server_key(only) if only is not None else ""
        self.parties: dict[str, Party] = {}
        self.found: dict[tuple[str, str], Connection] = {}
        self._nets: dict[int, Party] = {}

    def sees(self, system_id: int | None) -> bool:
        return self.visible is None or (system_id is not None and system_id in self.visible)

    def system(self, system_id: int) -> Party | None:
        key = server_key(system_id)
        party = self.parties.get(key)
        if party is None and system_id in self.facts.systems:
            party = self.parties[key] = Party(
                key,
                KIND_SERVER,
                self.facts.systems[system_id],
                system_id=system_id,
                foreign=not self.sees(system_id),
            )
        return party

    def entry(self, server_id: int) -> Party | None:
        """Ende zu einem Eintrag des Firewall-Managements: Server oder Client-Netz."""
        item = self.stock.get(server_id)
        if item is None:
            return None
        if not item.client_net and item.system_id is not None:
            return self.system(item.system_id)
        party = self._nets.get(server_id)
        if party is None:
            value = item.addresses[0][0] if item.addresses else ""
            party = Party(
                f"n{server_id}",
                KIND_NET if item.client_net else KIND_SERVER,
                item.name,
                net_id=server_id if item.client_net else None,
                value=value,
                foreign=not item.client_net and not self.sees(None),
            )
            self._nets[server_id] = party
        return party

    def add(
        self, source: Party | None, target: Party | None, evidence: Evidence
    ) -> Connection | None:
        if source is None or target is None or source.key == target.key:
            return None
        if self.only and self.only not in (source.key, target.key):
            return None
        if self.visible is not None and not (
            self.sees(source.system_id) or self.sees(target.system_id)
        ):
            return None
        key = (source.key, target.key)
        connection = self.found.get(key)
        if connection is None:
            connection = self.found[key] = Connection(source, target)
            self.parties.setdefault(source.key, source)
            self.parties.setdefault(target.key, target)
        connection.evidence.append(evidence)
        return connection

    def addresses(self, system_id: int) -> tuple[Address, ...]:
        item = self.by_system.get(system_id)
        return check_addresses(
            item.addresses if item else (), self.facts.reported.get(system_id, ())
        )

    def add_rules(self, rules: Iterable[StockRule], shown: Collection[int] | None) -> None:
        peers: dict[str, Party] = {}
        for rule in rules:
            if shown is not None and rule.id not in shown:
                continue
            own = self.entry(rule.server_id)
            peer = self.entry(rule.peer_id) if rule.peer_id is not None else None
            if peer is None:
                peer = peers.get(rule.peer)
                if peer is None:
                    peer = peers[rule.peer] = free_party(rule.peer)
            source, target = (own, peer) if rule.outbound else (peer, own)
            self.add(
                source,
                target,
                Evidence(
                    SOURCE_RULE,
                    rule.description,
                    rule.protocol,
                    rule.ports,
                    server_id=rule.server_id,
                    rule_id=rule.id,
                ),
            )

    def check(
        self, connection: Connection | None, book: RuleBook | None, protocol: str, ports: str
    ) -> None:
        """Gleicht einen Beleg mit den Regeln ab; von mehreren zählt das schlechteste Ergebnis."""
        if connection is None or book is None:
            return
        source, target = connection.source.system_id, connection.target.system_id
        if source is None or target is None:
            return
        result = book.check(self.addresses(source), self.addresses(target), protocol, ports)
        order = ("", CHECK_OK, CHECK_UNKNOWN, CHECK_MISSING)
        connection.check = max(connection.check, result, key=order.index)

    def add_services(self, book: RuleBook | None) -> None:
        for user_id, user, needed_id, needed in self.facts.requirements:
            source, target = self.system(user_id), self.system(needed_id)
            if source is None or target is None:
                continue
            if target.foreign:
                text = f"{user} braucht einen Dienst dort"
            elif source.foreign:
                text = f"ein Dienst dort braucht {needed}"
            else:
                text = f"{user} braucht {needed}"
            self.check(self.add(source, target, Evidence(SOURCE_SERVICE, text)), book, "", "")

    def add_manual(self, entries: Iterable[ConnectionEntry], book: RuleBook | None) -> None:
        for entry in entries:
            own = self.system(entry.system_id)
            if entry.peer_system_id is not None:
                peer = self.system(entry.peer_system_id)
            elif entry.peer_net_id is not None:
                peer = self.entry(entry.peer_net_id)
            else:
                peer = free_party(entry.peer_name)
            if own is None or peer is None:
                continue
            source, target = (peer, own) if entry.inbound else (own, peer)
            editable = not own.foreign and not peer.foreign
            connection = self.add(
                source,
                target,
                Evidence(
                    SOURCE_MANUAL,
                    entry.purpose,
                    entry.protocol,
                    entry.ports,
                    entry_id=entry.id if editable else None,
                ),
            )
            self.check(connection, book, entry.protocol, entry.ports)

    def add_sap(self, hosts: Iterable[SapHost]) -> None:
        for host in hosts:
            if host.system_id is not None:
                party = Party(f"a{host.sap_system_id}", KIND_SAP, f"SAP-System {host.sid}")
                text = f"Datenbank {host.database}"
                self.add(party, self.system(host.system_id), Evidence(SOURCE_SAP, text))


_SOURCE_ORDER = tuple(SOURCE_TITLES)


def load(
    database: Database,
    sources: ConnectionSources,
    *,
    with_rules: bool,
    with_parents: bool,
    sap: Sequence[SapHost] = (),
    only: int | None = None,
) -> Network:
    """Die Verbindungen für die laufende Anfrage, sortiert nach Quelle und Ziel.

    ``with_rules``: Der Benutzer sieht das Firewall-Management; sonst fehlen Regeln und
    Abgleich. ``with_parents``: Er sieht das Monitoring. ``sap`` ist schon auf ihn beschränkt.
    ``only``: nur Verbindungen dieses Systems (Reiter auf seiner Seite).
    """
    visible: set[int] | None = None
    shown_rules: Collection[int] | None = None
    with_rules = with_rules and sources.has_rules
    if teamscope.current() is not None:
        with database.connect() as conn:
            visible = {row[0] for row in conn.execute("SELECT id FROM systems")}
        shown_rules = sources.visible_rules() if with_rules else None
    with teamscope.unrestricted():
        facts = _read(database)
        stock, rules = sources.read(with_rules)
        entries = ConnectionStore(database).entries()
    builder = _Builder(facts, stock, visible, only)
    book = RuleBook((r.outbound, r.address, r.peer, r.protocol, r.ports) for r in rules)
    checker = book if with_rules else None
    builder.add_rules(rules, shown_rules)
    builder.add_services(checker)
    if with_parents:
        for child, parent in facts.parents:
            builder.add(builder.system(child), builder.system(parent), Evidence(SOURCE_PARENT))
    builder.add_sap(sap)
    builder.add_manual(entries, checker)

    network = Network(checked=with_rules)
    for connection in builder.found.values():
        connection.evidence.sort(key=lambda item: _SOURCE_ORDER.index(item.source))
    network.connections = sorted(
        builder.found.values(),
        key=lambda item: (item.source.name.casefold(), item.target.name.casefold(), item.key),
    )
    network.parties = builder.parties
    for system_id, name in facts.systems.items():
        if builder.sees(system_id):
            builder.system(system_id)
            item = builder.by_system.get(system_id)
            network.servers[server_key(system_id)] = StockServer(
                item.id if item else 0,
                system_id,
                name,
                team=item.team if item else "",
                environment=item.environment if item else "",
                products=item.products if item else (),
                tenants=item.tenants if item else (),
                addresses=builder.addresses(system_id),
            )
    return network


def match_names(names: dict[str, str], wanted: str) -> set[str]:
    """Kennungen (Kennung → Name) zu einer Eingabe: der genaue Name, sonst ein eindeutiger
    Kurzname, sonst alle Namen, die sie enthalten."""
    needle = wanted.strip().casefold()
    if not needle:
        return set(names)
    exact = {key for key, name in names.items() if name.casefold() == needle}
    if exact:
        return exact
    short = {key for key, name in names.items() if short_name(name) == needle}
    if len(short) == 1:
        return short
    return {key for key, name in names.items() if needle in name.casefold()}
