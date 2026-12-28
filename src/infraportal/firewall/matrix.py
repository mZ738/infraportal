"""Kommunikationsmatrix (seit 3.68.0): wer spricht mit wem, als Matrix und als Netzgraph.

Jede Regel hat eine Quelle und ein Ziel. Die eigene Seite ist der Server der Regel; das
Gegenstück ist eine Adresse, ein Netz oder Freitext. Gehört das Gegenstück zu einem erfassten
Server oder Client-Netz (gleiche Adresse bzw. gleiches Netz), zählt es als dieses.

Gruppiert wird nach Sachgebiet, Netz oder Server. Zeilen sind Quellen, Spalten Ziele, eine
Zelle zählt die Regeln. Der Netzgraph zeigt dieselben Gruppen als Knoten auf einem Kreis und die
Zellen als gerichtete Kanten; er wird als SVG auf dem Server gezeichnet (kein JavaScript).
"""

from __future__ import annotations

import ipaddress
import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from ..team_term import TERM, Titles
from .models import RuleMatch, ServerAddress, ServerRecord
from .validation import ServerRole

BY_TEAM = "team"
BY_NETWORK = "netz"
BY_SERVER = "server"
BY_TITLES = Titles({BY_TEAM: "{TERM.one}", BY_NETWORK: "Netz", BY_SERVER: "Server"})

UNKNOWN = "Unbekannt / extern"
NO_TEAM_KEY = "t:"
"""Kennung der Gruppe aller Server ohne Team; mit Team folgt der Name."""
_NO_TEAM_OLD = "t:ohne Sachgebiet"
NO_NETWORK = "ohne Netz"

MAX_AXIS = 60
"""Höchstens so viele Zeilen bzw. Spalten; mehr wird mit Filter Sachgebiet eingegrenzt."""
MAX_GRAPH_NODES = 40
"""Der Netzgraph bleibt bis zu so vielen Knoten lesbar."""


@dataclass(frozen=True, order=True)
class Endpoint:
    """Eine Gruppe der Matrix. ``key`` steht in Adressen (``von``/``nach``)."""

    sort: tuple[int, str]
    key: str
    label: str
    server_id: int | None = None


@dataclass
class Cell:
    matches: list[RuleMatch] = field(default_factory=list)
    statuses: list[str] = field(default_factory=list)
    """Stand der Portprüfung je Regel (portcheck.RuleCheck.status), leer ohne Prüfung."""

    @property
    def count(self) -> int:
        return len(self.matches)

    @property
    def status(self) -> str:
        """closed, wenn eine Regel nicht offen ist; confirmed, wenn alle bestätigt sind."""
        if any(s in ("closed", "error") for s in self.statuses):
            return "closed"
        if self.statuses and all(s == "confirmed" for s in self.statuses):
            return "confirmed"
        if any(s == "confirmed" for s in self.statuses):
            return "partial"
        return ""


@dataclass(frozen=True)
class Matrix:
    by: str
    sources: tuple[Endpoint, ...]
    destinations: tuple[Endpoint, ...]
    cells: Mapping[tuple[str, str], Cell]
    truncated: bool

    def cell(self, source: str, destination: str) -> Cell | None:
        return self.cells.get((source, destination))

    @property
    def rule_count(self) -> int:
        return sum(cell.count for cell in self.cells.values())


class _Index:
    """Erfasste Server und Client-Netze nach Adresse bzw. Netz, dazu alle bekannten Netze."""

    def __init__(self, servers: Iterable[ServerRecord]) -> None:
        self.by_value: dict[str, tuple[ServerRecord, ServerAddress | None]] = {}
        networks: dict[str, ipaddress.IPv4Network | ipaddress.IPv6Network] = {}
        for server in servers:
            if server.is_client_net:
                if server.ip_address:
                    self.by_value.setdefault(server.ip_address, (server, None))
                continue
            for address in server.addresses:
                self.by_value.setdefault(address.ip_address, (server, address))
                if address.network:
                    try:
                        networks[address.network] = ipaddress.ip_network(
                            address.network, strict=False
                        )
                    except ValueError:
                        continue
        # Engstes Netz zuerst, damit eine Adresse in das genaueste fällt.
        self.networks = sorted(networks.items(), key=lambda item: -item[1].prefixlen)

    def network_of(self, value: str) -> str:
        try:
            ip = ipaddress.ip_network(value, strict=False)
        except ValueError:
            return ""
        for text, network in self.networks:
            if ip.version == network.version and ip.subnet_of(network):  # type: ignore[arg-type]
                return text
        return ""


def group_key(value: str) -> str:
    """Die Kennung einer Gruppe aus einer Adresse, auch aus einem Link bis 4.x."""
    return NO_TEAM_KEY if value == _NO_TEAM_OLD else value


def _own(server: ServerRecord, address: ServerAddress | None, by: str) -> Endpoint:
    if by == BY_SERVER or (server.is_client_net and by == BY_TEAM):
        return Endpoint((0, server.name.casefold()), f"s{server.id}", server.name, server.id)
    if by == BY_TEAM:
        if not server.team:
            return Endpoint((2, ""), NO_TEAM_KEY, f"ohne {TERM.one}")
        return Endpoint((1, server.team.casefold()), f"t:{server.team}", server.team)
    network = (address.network if address else "") or (
        server.ip_address if server.is_client_net else ""
    )
    if not network:
        return Endpoint((2, NO_NETWORK), "n:", NO_NETWORK)
    return Endpoint((1, _network_sort(network)), f"n:{network}", network)


def _network_sort(value: str) -> str:
    try:
        network = ipaddress.ip_network(value, strict=False)
    except ValueError:
        return "z" + value.casefold()
    return f"{network.version}{int(network.network_address):040d}{network.prefixlen:03d}"


def _peer(value: str, index: _Index, by: str) -> Endpoint:
    known = index.by_value.get(value)
    if known is not None:
        return _own(known[0], known[1], by)
    if by == BY_NETWORK:
        network = index.network_of(value)
        if network:
            return Endpoint((1, _network_sort(network)), f"n:{network}", network)
        try:
            ipaddress.ip_network(value, strict=False)
        except ValueError:
            return Endpoint((3, UNKNOWN), "x", UNKNOWN)
        if "/" in value:
            return Endpoint((1, _network_sort(value)), f"n:{value}", value)
        return Endpoint((3, UNKNOWN), "x", UNKNOWN)
    if by == BY_SERVER:
        return Endpoint((2, value.casefold()), f"p:{value}", value)
    return Endpoint((3, UNKNOWN), "x", UNKNOWN)


def build(
    matches: Iterable[RuleMatch],
    servers: Iterable[ServerRecord],
    by: str,
    *,
    statuses: Mapping[int, str] | None = None,
) -> Matrix:
    """Matrix nach ``by`` (``BY_TEAM``, ``BY_NETWORK``, ``BY_SERVER``)."""
    index = _Index(servers)
    cells: dict[tuple[str, str], Cell] = {}
    sources: dict[str, Endpoint] = {}
    destinations: dict[str, Endpoint] = {}
    for match in matches:
        rule = match.rule
        own = _own(match.server, match.server.address(rule.address_id), by)
        peer = _peer(rule.peer, index, by)
        source, destination = (own, peer) if rule.server_role is ServerRole.SOURCE else (peer, own)
        sources.setdefault(source.key, source)
        destinations.setdefault(destination.key, destination)
        cell = cells.setdefault((source.key, destination.key), Cell())
        cell.matches.append(match)
        if statuses is not None and rule.id in statuses:
            cell.statuses.append(statuses[rule.id])
    rows = sorted(sources.values())
    columns = sorted(destinations.values())
    truncated = len(rows) > MAX_AXIS or len(columns) > MAX_AXIS
    return Matrix(by, tuple(rows[:MAX_AXIS]), tuple(columns[:MAX_AXIS]), cells, truncated)


# --- Netzgraph ------------------------------------------------------------------------------


@dataclass(frozen=True)
class GraphNode:
    key: str
    label: str
    x: float
    y: float
    anchor: str
    label_x: float
    label_y: float


@dataclass(frozen=True)
class GraphEdge:
    source: str
    destination: str
    path: str
    width: float
    count: int
    status: str
    title: str


@dataclass(frozen=True)
class Graph:
    size: int
    nodes: tuple[GraphNode, ...]
    edges: tuple[GraphEdge, ...]


GRAPH_SIZE = 760
_RADIUS = 260
_NODE_RADIUS = 7


def graph(matrix: Matrix) -> Graph | None:
    """Knoten auf einem Kreis, Kanten als leicht gebogene Pfeile; None bei zu vielen Knoten."""
    nodes: dict[str, Endpoint] = {}
    for endpoint in (*matrix.sources, *matrix.destinations):
        nodes.setdefault(endpoint.key, endpoint)
    if not nodes or len(nodes) > MAX_GRAPH_NODES or matrix.truncated:
        return None
    center = GRAPH_SIZE / 2
    placed: dict[str, GraphNode] = {}
    ordered = sorted(nodes.values())
    for number, endpoint in enumerate(ordered):
        angle = 2 * math.pi * number / len(ordered) - math.pi / 2
        x = center + _RADIUS * math.cos(angle)
        y = center + _RADIUS * math.sin(angle)
        label_x = center + (_RADIUS + 14) * math.cos(angle)
        label_y = center + (_RADIUS + 14) * math.sin(angle) + 4
        anchor = "start" if math.cos(angle) > 0.2 else "end" if math.cos(angle) < -0.2 else "middle"
        if anchor == "middle":
            label_y += 10 if math.sin(angle) > 0 else -6
        label = endpoint.label if len(endpoint.label) <= 28 else endpoint.label[:27] + "…"
        placed[endpoint.key] = GraphNode(
            endpoint.key,
            label,
            round(x, 1),
            round(y, 1),
            anchor,
            round(label_x, 1),
            round(label_y, 1),
        )
    edges: list[GraphEdge] = []
    for (source, destination), cell in sorted(matrix.cells.items()):
        if source not in placed or destination not in placed:
            continue
        a, b = placed[source], placed[destination]
        width = round(1.5 + math.log2(cell.count), 1)
        title = f"{nodes[source].label} → {nodes[destination].label}: {cell.count} Regel(n)"
        if source == destination:
            # Schleife zur Mitte für Regeln innerhalb einer Gruppe (außen steht die Beschriftung).
            dx, dy = a.x - center, a.y - center
            length = math.hypot(dx, dy) or 1
            ox, oy = -dx / length * 40, -dy / length * 40
            px, py = -dy / length * 14, dx / length * 14
            path = (
                f"M{a.x},{a.y} C{a.x + ox + px:.1f},{a.y + oy + py:.1f}"
                f" {a.x + ox - px:.1f},{a.y + oy - py:.1f} {a.x},{a.y}"
            )
        else:
            # Leicht zur Mitte gebogen; Hin- und Rückweg liegen so nebeneinander.
            mx, my = (a.x + b.x) / 2, (a.y + b.y) / 2
            dx, dy = b.x - a.x, b.y - a.y
            length = math.hypot(dx, dy) or 1
            cx, cy = mx - dy / length * 24, my + dx / length * 24
            # Endpunkt vor dem Knoten, damit die Pfeilspitze sichtbar bleibt.
            ex = b.x - (b.x - cx) / (math.hypot(b.x - cx, b.y - cy) or 1) * (_NODE_RADIUS + 3)
            ey = b.y - (b.y - cy) / (math.hypot(b.x - cx, b.y - cy) or 1) * (_NODE_RADIUS + 3)
            path = f"M{a.x},{a.y} Q{cx:.1f},{cy:.1f} {ex:.1f},{ey:.1f}"
        edges.append(GraphEdge(source, destination, path, width, cell.count, cell.status, title))
    return Graph(GRAPH_SIZE, tuple(placed.values()), tuple(edges))
