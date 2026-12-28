"""Server / Systeme: Abhängigkeiten zwischen Diensten als Baum (seit 3.62.0).

Je Dienst lässt sich pflegen, welche anderen Dienste er braucht, auf demselben oder einem
anderen Server (``AutoStartStore.set_requirements``, Tabelle ``service_requirements``). Das ist
eine eigene Einstellung und hängt nicht am automatischen Start; der nutzt die Liste als
Voraussetzungen, wenn er eingestellt ist.

Dieses Modul liest die gepflegten Abhängigkeiten als Ganzes und baut daraus Bäume in beide
Richtungen: „braucht“ (abwärts) und „wird gebraucht von“ (aufwärts). Der Stand je Dienst ist
der der letzten Abfrage seines Servers; meldet ein Server den Dienst nicht mehr, steht er als
„nicht gemeldet“ im Baum. Kreise gibt es nicht: Das Speichern lehnt sie ab.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ..db import Database

MAX_DEPTH = 12
"""So tief wird ein Baum gezeichnet; darunter steht ein Hinweis statt weiterer Äste."""

Key = tuple[int, str]

_EDGES = (
    "SELECT r.system_id, y.name AS server, r.name, COALESCE(s.display_name, '') AS display_name,"
    " COALESCE(s.status, '') AS status, r.req_system_id, q.name AS req_server, r.req_name,"
    " COALESCE(t.display_name, '') AS req_display_name, COALESCE(t.status, '') AS req_status"
    " FROM service_requirements r"
    " JOIN systems y ON y.id = r.system_id"
    " JOIN systems q ON q.id = r.req_system_id"
    " LEFT JOIN system_services s ON s.system_id = r.system_id AND s.name = r.name"
    " LEFT JOIN system_services t ON t.system_id = r.req_system_id AND t.name = r.req_name"
)


@dataclass(frozen=True)
class Node:
    """Ein Dienst auf einem Server mit dem Stand der letzten Abfrage; '' = nicht gemeldet."""

    system_id: int
    server: str
    name: str
    display_name: str = ""
    status: str = ""

    @property
    def key(self) -> Key:
        return (self.system_id, self.name)

    @property
    def title(self) -> str:
        return self.display_name or self.name

    @property
    def running(self) -> bool:
        return self.status == "Running"


@dataclass(frozen=True)
class Branch:
    """Ein Knoten im gezeichneten Baum mit seinen Ästen."""

    node: Node
    children: tuple[Branch, ...] = ()
    cut: bool = False
    """Hier ginge es weiter, der Baum ist aber schon ``MAX_DEPTH`` tief."""

    @property
    def size(self) -> int:
        return 1 + sum(child.size for child in self.children)

    def all_keys(self) -> set[Key]:
        found = {self.node.key}
        for child in self.children:
            found |= child.all_keys()
        return found


@dataclass(frozen=True)
class Dependent:
    """Ein Dienst eines anderen Servers, der einen Dienst dieses Servers braucht."""

    system_id: int
    server: str
    name: str
    needs: str


@dataclass
class Graph:
    """Alle gepflegten Abhängigkeiten."""

    nodes: dict[Key, Node] = field(default_factory=dict)
    needs: dict[Key, list[Key]] = field(default_factory=dict)
    needed_by: dict[Key, list[Key]] = field(default_factory=dict)

    def _sorted(self, keys: list[Key]) -> list[Key]:
        return sorted(
            keys, key=lambda k: (self.nodes[k].server.casefold(), self.nodes[k].name.casefold())
        )

    def tree(self, key: Key, *, up: bool = False, depth: int = 0) -> Branch | None:
        """Baum ab diesem Dienst: was er braucht, oder mit ``up``, wer ihn braucht."""
        node = self.nodes.get(key)
        if node is None:
            return None
        following = self._sorted((self.needed_by if up else self.needs).get(key, []))
        if depth >= MAX_DEPTH:
            return Branch(node, cut=bool(following))
        children = [self.tree(item, up=up, depth=depth + 1) for item in following]
        return Branch(node, tuple(child for child in children if child is not None))

    def roots(self) -> list[Key]:
        """Dienste, die etwas brauchen und die selbst niemand braucht: die Spitzen der Bäume."""
        return self._sorted([key for key in self.needs if key not in self.needed_by])

    def servers(self) -> list[tuple[int, str]]:
        """Server, die in einer Abhängigkeit vorkommen, nach Namen."""
        found = {(node.system_id, node.server) for node in self.nodes.values()}
        return sorted(found, key=lambda item: item[1].casefold())

    def dependents_elsewhere(self, system_id: int) -> list[Dependent]:
        """Dienste anderer Server, die direkt oder über Zwischenschritte von diesem abhängen."""
        found: dict[Key, str] = {}
        todo = [(key, key[1]) for key in self.needed_by if key[0] == system_id]
        seen: set[tuple[Key, str]] = set()
        while todo:
            key, origin = todo.pop()
            if (key, origin) in seen:
                continue
            seen.add((key, origin))
            for user in self.needed_by.get(key, []):
                if user[0] != system_id:
                    found.setdefault(user, origin)
                todo.append((user, origin))
        return [
            Dependent(key[0], self.nodes[key].server, key[1], found[key])
            for key in self._sorted(list(found))
        ]


class DependencyReader:
    def __init__(self, database: Database) -> None:
        self._db = database

    def graph(self) -> Graph:
        graph = Graph()
        with self._db.connect() as conn:
            rows = conn.execute(_EDGES).fetchall()
        for row in rows:
            user = Node(
                row["system_id"], row["server"], row["name"], row["display_name"], row["status"]
            )
            needed = Node(
                row["req_system_id"],
                row["req_server"],
                row["req_name"],
                row["req_display_name"],
                row["req_status"],
            )
            graph.nodes.setdefault(user.key, user)
            graph.nodes.setdefault(needed.key, needed)
            graph.needs.setdefault(user.key, []).append(needed.key)
            graph.needed_by.setdefault(needed.key, []).append(user.key)
        return graph
