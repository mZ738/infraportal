"""Hierarchie der Arbeitselemente unter den eingetragenen Epics, gelesen aus Azure DevOps.

Eingetragen sind nur die Nummern der Epics. Alles darunter (weitere Epics, Feature oder Funktion,
User Storys) liest das Portal Ebene für Ebene über die Verknüpfung „untergeordnet“. Unterhalb
eines Elements, unter dem Aufgaben entstehen (Vorgabe: User Story), wird nicht weitergelesen.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Protocol

from ..integrations.azuredevops.client import LINK_CHILD, WorkItemDraft
from ..integrations.azuredevops.config import MAX_WORK_ITEM_ID
from .config import TicketAppSettings

MAX_DEPTH = 8
MAX_NODES = 3000
_MAX_TEXT = 300


class TicketClient(Protocol):
    """Was die Anwendung von Azure DevOps braucht (``AzureDevOpsClient``; Tests stellen es nach)."""

    def work_items(self, ids: list[int]) -> list[dict[str, object]]: ...

    def type_fields(self, project: str, work_item_type: str) -> list[dict[str, object]]: ...

    def work_item_types(self, project: str) -> list[str]: ...

    def create(self, draft: WorkItemDraft) -> int: ...

    def validate(self, draft: WorkItemDraft) -> None: ...

    def upload_attachment(self, project: str, file_name: str, data: bytes) -> str:
        """Seit 4.6.0: Anhang hochladen, liefert seine Adresse (Bilder am Ticket)."""
        ...


@dataclass(frozen=True)
class Node:
    id: int
    type: str
    title: str
    state: str
    project: str
    area: str
    iteration: str
    tags: tuple[str, ...]
    assigned_to: str
    child_ids: tuple[int, ...]
    """Alle untergeordneten Elemente laut Azure DevOps, auch nicht gelesene (Aufgaben)."""
    children: tuple[int, ...] = ()
    """Die gelesenen untergeordneten Elemente."""

    @property
    def label(self) -> str:
        return f"#{self.id} {self.title}"


@dataclass(frozen=True)
class Tree:
    nodes: dict[int, Node] = field(default_factory=dict)
    roots: tuple[int, ...] = ()
    missing: tuple[int, ...] = ()
    """Eingetragene Epics, die Azure DevOps nicht liefert (gibt es nicht oder nicht sichtbar)."""
    truncated: bool = False
    leads: frozenset[int] = frozenset()
    """Elemente, unter denen (oder an denen) eine Aufgabe entstehen kann."""
    container_types: frozenset[str] = frozenset()

    def get(self, node_id: int | None) -> Node | None:
        return self.nodes.get(node_id) if node_id is not None else None


def _text(value: object) -> str:
    return " ".join(value.split())[:_MAX_TEXT] if isinstance(value, str) else ""


def _person(value: object) -> str:
    """„Zugewiesen an“ kommt je nach API-Version als Text oder als Objekt."""
    if isinstance(value, dict):
        return _text(value.get("displayName")) or _text(value.get("uniqueName"))
    return _text(value)


def _child_ids(item: dict[str, object]) -> tuple[int, ...]:
    found: list[int] = []
    relations = item.get("relations")
    for relation in relations if isinstance(relations, list) else ():
        if not isinstance(relation, dict) or relation.get("rel") != LINK_CHILD:
            continue
        url = relation.get("url")
        tail = url.rstrip("/").rsplit("/", 1)[-1] if isinstance(url, str) else ""
        if tail.isascii() and tail.isdigit() and len(tail) <= 10:
            number = int(tail)
            if 1 <= number <= MAX_WORK_ITEM_ID and number not in found:
                found.append(number)
    return tuple(found)


def parse_item(item: dict[str, object]) -> Node | None:
    """Ein Arbeitselement aus der Antwort; ``None``, wenn Nummer oder Felder fehlen."""
    number, fields = item.get("id"), item.get("fields")
    if isinstance(number, bool) or not isinstance(number, int) or not isinstance(fields, dict):
        return None
    tags = _text(fields.get("System.Tags"))
    return Node(
        id=number,
        type=_text(fields.get("System.WorkItemType")),
        title=_text(fields.get("System.Title")),
        state=_text(fields.get("System.State")),
        project=_text(fields.get("System.TeamProject")),
        area=_text(fields.get("System.AreaPath")),
        iteration=_text(fields.get("System.IterationPath")),
        tags=tuple(part.strip() for part in tags.split(";") if part.strip()),
        assigned_to=_person(fields.get("System.AssignedTo")),
        child_ids=_child_ids(item),
    )


def load_tree(client: TicketClient, settings: TicketAppSettings) -> Tree:
    """Liest die Epics und alles darunter, eine Anfrage je Ebene und 200 Elementen."""
    nodes: dict[int, Node] = {}
    level = list(settings.epics)
    truncated = False
    for _ in range(MAX_DEPTH):
        if not level:
            break
        if len(nodes) + len(level) > MAX_NODES:
            level = level[: max(0, MAX_NODES - len(nodes))]
            truncated = True
        following: list[int] = []
        for item in client.work_items(level):
            node = parse_item(item)
            if node is None or node.id in nodes or node.id not in level:
                continue
            nodes[node.id] = node
            # Unter einer User Story wird nicht weitergelesen: Dort hängen die Aufgaben.
            if not settings.is_parent(node.type):
                following.extend(child for child in node.child_ids if child not in nodes)
        level = list(dict.fromkeys(following))
    else:
        truncated = truncated or bool(level)

    def visible(node: Node) -> bool:
        return node.id in settings.epics or not settings.is_hidden(node.state)

    linked = {
        number: Node(
            **{
                **node.__dict__,
                "children": tuple(
                    sorted(
                        (c for c in node.child_ids if c in nodes and visible(nodes[c])),
                        key=lambda c: (nodes[c].title.casefold(), c),
                    )
                ),
            }
        )
        for number, node in nodes.items()
    }
    leads: set[int] = set()

    def walk(number: int, seen: frozenset[int]) -> bool:
        node = linked[number]
        found = settings.is_parent(node.type)
        for child in node.children:
            if child not in seen and walk(child, seen | {child}):
                found = True
        if found:
            leads.add(number)
        return found

    roots = tuple(number for number in settings.epics if number in linked)
    for root in roots:
        walk(root, frozenset({root}))
    container_types = frozenset(
        linked[number].type.casefold()
        for number in leads
        if not settings.is_parent(linked[number].type)
    )
    return Tree(
        nodes=linked,
        roots=roots,
        missing=tuple(number for number in settings.epics if number not in linked),
        truncated=truncated,
        leads=frozenset(leads),
        container_types=container_types,
    )


@dataclass(frozen=True)
class Level:
    """Eine Auswahlliste: Beschriftung, wählbare Elemente, gewähltes Element."""

    label: str
    options: tuple[Node, ...]
    selected: Node | None


def offered(tree: Tree, settings: TicketAppSettings, ids: tuple[int, ...]) -> tuple[Node, ...]:
    """Was in einer Liste steht: Elemente, unter denen Aufgaben entstehen, und Behälter dafür
    (auch leere). Aufgaben oder Fehler, die direkt unter einem Feature hängen, stehen nicht da."""
    return tuple(
        tree.nodes[number]
        for number in ids
        if number in tree.leads
        or settings.is_parent(tree.nodes[number].type)
        or tree.nodes[number].type.casefold() in tree.container_types
    )


def levels(tree: Tree, settings: TicketAppSettings, chosen: list[int | None]) -> list[Level]:
    """Die Auswahllisten zur bisherigen Wahl. Passt eine Wahl nicht zur Ebene darüber, endet die
    Kette dort; eine geänderte Wahl oben verwirft so alles darunter."""
    found: list[Level] = []
    options = tuple(tree.nodes[number] for number in tree.roots)
    for depth in range(MAX_DEPTH + 1):
        if not options:
            break
        types = list(dict.fromkeys(node.type for node in options if node.type))
        wanted = chosen[depth] if depth < len(chosen) else None
        selected = next((node for node in options if node.id == wanted), None)
        found.append(Level(" / ".join(types) or "Element", options, selected))
        if selected is None or settings.is_parent(selected.type):
            break
        options = offered(tree, settings, selected.children)
    return found


class TreeCache:
    """Hält die gelesene Hierarchie für einige Minuten; ein Leser zur Zeit."""

    def __init__(self, client: TicketClient, settings: TicketAppSettings) -> None:
        self._client = client
        self._settings = settings
        self._lock = threading.Lock()
        self._tree: Tree | None = None
        self._loaded = 0.0

    def get(self, *, fresh: bool = False) -> Tree:
        with self._lock:
            age = time.monotonic() - self._loaded
            if fresh or self._tree is None or age >= self._settings.cache_minutes * 60:
                self._tree = load_tree(self._client, self._settings)
                self._loaded = time.monotonic()
            return self._tree

    def drop(self) -> None:
        with self._lock:
            self._tree = None
