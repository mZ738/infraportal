"""Server / Systeme: Auswahl und Anordnung des Netzgraphen der Verbindungen.

In der Mitte steht jeder Server, auf den der Filter passt, einzeln; links stehen Gegenstellen, die
vor allem Quelle sind, rechts solche, die vor allem Ziel sind. So bleibt der häufige Fall lesbar:
ein Client-Netz links, viele Server eines Produkts, rechts ein Verwaltungsserver. Mit „zwei
Schritte weit“ kommt außen je eine Spalte dazu.

Gerechnet wird auf dem Server; die Vorlage zeichnet daraus ein SVG in fester Größe, damit die
Schrift lesbar bleibt. Der Rahmen scrollt, nicht die Seite.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Iterable
from dataclasses import dataclass

from .connections import SOURCE_RULE, Connection, Party

SCOPE_ONLY = "nur"
SCOPE_DIRECT = "direkt"
SCOPE_TWO = "zwei"
SCOPES = (SCOPE_ONLY, SCOPE_DIRECT, SCOPE_TWO)

MAX_NODES = 150
MAX_EDGES = 800
"""Darüber ist kein Graph mehr lesbar; die Seite sagt das und zeigt nur die Liste."""

NODE_WIDTH = 190
NODE_HEIGHT = 20
ROW = 26
GAP = 150
MARGIN = 10
_ARC = 130
"""Platz rechts der letzten Spalte, wenn Knoten derselben Spalte verbunden sind."""
_VIEW = 620
"""Kurze Spalten stehen in der Mitte dieses oberen Ausschnitts statt weit unten."""
_LABEL = 27


def in_scope(
    connections: Iterable[Connection], core: Collection[str], scope: str
) -> list[Connection]:
    """Die Verbindungen zum Umfang: beide Enden in der Auswahl, mindestens eines, oder dazu die
    Verbindungen der direkten Gegenstellen."""
    items = list(connections)
    if scope == SCOPE_ONLY:
        return [c for c in items if c.source.key in core and c.target.key in core]
    direct = [c for c in items if c.source.key in core or c.target.key in core]
    if scope != SCOPE_TWO:
        return direct
    near = set(core).union(*(c.key for c in direct)) if direct else set(core)
    return [c for c in items if c.source.key in near or c.target.key in near]


@dataclass(frozen=True)
class Node:
    number: int
    party: Party
    label: str
    x: float
    y: float
    core: bool
    degree: int

    @property
    def text_y(self) -> float:
        return self.y + 14

    @property
    def title(self) -> str:
        """Voller Name und Art, für Tooltip und Vorlesen."""
        count = f"{self.degree} Verbindung{'' if self.degree == 1 else 'en'}"
        outside = "" if self.core else ", außerhalb des Filters"
        return f"{self.party.kind_title} {self.party.name}: {count}{outside}"


@dataclass(frozen=True)
class Edge:
    source: int
    target: int
    path: str
    kind: str
    """„rule“: nur Regeln, „need“: auch eine Abhängigkeit oder gepflegte Verbindung, „missing“:
    dazu ist keine Regel dokumentiert."""
    core: bool
    """Berührt einen Server der Auswahl."""
    title: str


@dataclass(frozen=True)
class Graph:
    width: int
    height: int
    nodes: tuple[Node, ...]
    edges: tuple[Edge, ...]
    left: bool
    right: bool


def _labels(parties: Iterable[Party]) -> dict[str, str]:
    """Kurzname, wo er eindeutig ist; sonst der volle Name, beide auf die Breite gekürzt."""
    items = list(parties)
    count: dict[str, int] = defaultdict(int)

    def short(party: Party) -> str:
        return party.name.split(".", 1)[0] if party.system_id is not None else party.name

    for party in items:
        count[short(party).casefold()] += 1
    labels = {}
    for party in items:
        text = short(party) if count[short(party).casefold()] == 1 else party.name
        labels[party.key] = text if len(text) <= _LABEL else text[: _LABEL - 1] + "…"
    return labels


def _columns(connections: list[Connection], core: set[str]) -> dict[str, int]:
    """Spalte je Knoten: 0 in der Mitte, -1/1 direkt daneben, -2/2 im zweiten Schritt."""
    balance: dict[str, int] = defaultdict(int)
    for item in connections:
        if item.target.key in core and item.source.key not in core:
            balance[item.source.key] -= 1
        elif item.source.key in core and item.target.key not in core:
            balance[item.target.key] += 1
    column = dict.fromkeys(core, 0)
    column.update({key: -1 if value < 0 else 1 for key, value in balance.items()})
    for item in connections:
        for own, other in ((item.source.key, item.target.key), (item.target.key, item.source.key)):
            if own not in column and abs(column.get(other, 0)) == 1:
                column[own] = 2 * column[other]
    return column


def _title(item: Connection) -> str:
    services = [e.service for e in item.evidence if e.service]
    text = f"{item.source.name} → {item.target.name}: {', '.join(item.source_titles)}"
    if services:
        text += " · " + ", ".join(dict.fromkeys(services[:6])) + (" …" if len(services) > 6 else "")
    return text + (f" · {item.check_title}" if item.missing else "")


def _path(a: Node, b: Node) -> str:
    ya, yb = a.y + NODE_HEIGHT / 2, b.y + NODE_HEIGHT / 2
    if a.x == b.x:
        # Bogen rechts neben der Spalte, je weiter auseinander, desto weiter außen.
        start = a.x + NODE_WIDTH
        bend = min(_ARC - 20, 36 + abs(yb - ya) * 0.3) * 4 / 3
        return (
            f"M{start},{ya:.0f} C{start + bend:.0f},{ya:.0f}"
            f" {start + bend:.0f},{yb:.0f} {start + 2},{yb:.0f}"
        )
    if a.x < b.x:
        start, end, bend = a.x + NODE_WIDTH, b.x - 2, GAP / 2
    else:
        start, end, bend = a.x, b.x + NODE_WIDTH + 2, -GAP / 2
    return (
        f"M{start:.0f},{ya:.0f} C{start + bend:.0f},{ya:.0f}"
        f" {end - bend:.0f},{yb:.0f} {end:.0f},{yb:.0f}"
    )


def layout(core: Iterable[Party], connections: list[Connection]) -> Graph | None:
    """Der Graph, oder None, wenn er zu groß würde (:data:`MAX_NODES`, :data:`MAX_EDGES`)."""
    parties = {party.key: party for party in core}
    core_keys = set(parties)
    for item in connections:
        parties.setdefault(item.source.key, item.source)
        parties.setdefault(item.target.key, item.target)
    if len(parties) > MAX_NODES or len(connections) > MAX_EDGES:
        return None
    degree: dict[str, int] = defaultdict(int)
    neighbours: dict[str, list[str]] = defaultdict(list)
    for item in connections:
        for own, other in ((item.source.key, item.target.key), (item.target.key, item.source.key)):
            degree[own] += 1
            neighbours[own].append(other)
    column = _columns(connections, core_keys)
    columns: dict[int, list[str]] = defaultdict(list)
    for key in parties:
        columns[column.get(key, 2)].append(key)

    row: dict[str, float] = {}
    # Von der Mitte nach außen: Außen richtet sich jede Spalte nach der Lage ihrer Nachbarn.
    for number in sorted(columns, key=abs):

        def place(key: str) -> tuple[float, str]:
            known = [row[other] for other in neighbours[key] if other in row]
            return (sum(known) / len(known) if known else 0.0, parties[key].name.casefold())

        if number == 0:
            keys = sorted(columns[0], key=lambda k: (not degree[k], parties[k].name.casefold()))
        else:
            keys = sorted(columns[number], key=place)
        columns[number] = keys
        for position, key in enumerate(keys):
            row[key] = position - len(keys) / 2

    tallest = max((len(keys) for keys in columns.values()), default=0) * ROW
    numbers = sorted(columns)
    labels = _labels(parties.values())
    nodes: dict[str, Node] = {}
    for index, number in enumerate(numbers):
        height = len(columns[number]) * ROW
        top = MARGIN + max(0, (min(tallest, _VIEW) - height) / 2)
        for position, key in enumerate(columns[number]):
            nodes[key] = Node(
                len(nodes),
                parties[key],
                labels[key],
                MARGIN + index * (NODE_WIDTH + GAP),
                round(top + position * ROW, 1),
                key in core_keys,
                degree[key],
            )
    last = max((node.x for node in nodes.values()), default=0)
    edges = []
    arc = False
    for item in connections:
        a, b = nodes[item.source.key], nodes[item.target.key]
        arc = arc or (a.x == b.x == last)
        edges.append(
            Edge(
                a.number,
                b.number,
                _path(a, b),
                "missing"
                if item.missing
                else "rule"
                if all(e.source == SOURCE_RULE for e in item.evidence)
                else "need",
                a.core or b.core,
                _title(item),
            )
        )
    # Blasse Kanten zuerst, damit die der Auswahl oben liegen.
    edges.sort(key=lambda edge: edge.core)
    return Graph(
        int(last + NODE_WIDTH + MARGIN + (_ARC if arc else 0)),
        int(tallest + 2 * MARGIN),
        tuple(nodes.values()),
        tuple(edges),
        any(number < 0 for number in numbers),
        any(number > 0 for number in numbers),
    )
