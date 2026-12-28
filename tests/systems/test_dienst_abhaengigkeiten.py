"""Seit 3.62.0: Abhängigkeiten zwischen Diensten als eigene Einstellung und als Baum.

Je Dienst lässt sich pflegen, welche anderen Dienste er braucht, auch ohne automatischen Start
und auf jedem Server mit gemeldeten Diensten. Die Seite „Abhängigkeiten“ zeigt die Bäume in
beide Richtungen; der Neustart eines Servers nennt, was auf anderen Servern davon abhängt.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing

from infraportal.db import Database
from infraportal.systems.dependencies import MAX_DEPTH, DependencyReader, Graph, Node

from .test_autostart import World
from .test_autostart_voraussetzungen import DB, depend, requirements, set_status, world

__all__ = ["world"]

TREE = "/systems/dependencies"


def test_dependencies_need_no_automatic_start(world: World) -> None:
    assert depend(world, "db01/sqldienst\nlaeuft").status_code == 303
    assert requirements(world) == [(1, "appdienst", 1, "laeuft"), (1, "appdienst", 2, "sqldienst")]
    # Kein automatischer Start eingestellt, und nichts wird deshalb gestartet.
    assert world.rows() == {}
    world.run()
    assert world.server.calls == []
    assert world.starter.waiting() == []

    page = world.client.get("/systems/systems/1").text
    assert "<th>Abhängigkeiten</th>" in page
    assert f'braucht {DB}: sqldienst <span class="pill">gestoppt</span>, laeuft' in page
    assert "/systems/dependencies?system=1&amp;name=appdienst" in page
    assert "/systems/systems/1/services/dependencies?name=appdienst" in page
    # Auf dem anderen Server steht, dass der Dienst gebraucht wird.
    other = world.client.get("/systems/systems/2").text
    assert "gebraucht von 1 Dienst<" in other

    with closing(sqlite3.connect(world.settings.database_path)) as conn:
        (target,) = conn.execute(
            "SELECT target FROM audit_log WHERE action = 'Abhängigkeiten eines Dienstes ändern'"
        ).fetchone()
    assert target.endswith(f"appdienst: {DB}: sqldienst, laeuft")


def test_the_tree_page_shows_both_directions(world: World) -> None:
    empty = world.client.get(TREE).text
    assert "Noch ist keine Abhängigkeit gepflegt" in empty
    assert depend(world, "db01/sqldienst\nlaeuft").status_code == 303
    assert depend(world, "aus", name="laeuft").status_code == 303

    page = world.client.get(TREE).text
    assert "1 Baum, 3 Abhängigkeiten insgesamt" in page
    # Oben der Dienst, den niemand braucht; darunter, was er braucht, auch über zwei Stufen.
    assert page.index(">Appdienst</a>") < page.index(">Laeuft</a>") < page.index(">Aus</a>")
    assert f'<a href="/systems/systems/2#services">{DB}</a>' in page
    assert '<span class="pill">gestoppt</span>' in page
    assert 'aria-current="page">Abhängigkeiten</a>' in page

    # Filter nach Server: db01 kommt im Baum vor, ein Server ohne Abhängigkeit nicht.
    assert "1 Baum" in world.client.get(TREE, params={"system": "2"}).text
    assert (
        "In keinem Baum kommt dieser Server vor"
        in world.client.get(TREE, params={"system": "99"}).text
    )

    # Ein Dienst allein: was er braucht und wer ihn braucht.
    focus = world.client.get(TREE, params={"system": "1", "name": "laeuft"}).text
    needs, used = focus.index("<h2>Braucht</h2>"), focus.index("<h2>Wird gebraucht von</h2>")
    assert needs < focus.index(">Aus</a>") < used < focus.index(">Appdienst</a>")
    leaf = world.client.get(TREE, params={"system": "2", "name": "sqldienst"}).text
    assert "Für diesen Dienst ist keine Abhängigkeit gepflegt" in leaf
    assert ">Appdienst</a>" in leaf
    # Nur gemeldete Dienste.
    missing = world.client.get(TREE, params={"system": "1", "name": "gibtesnicht"})
    assert missing.status_code == 404

    # Der Stand folgt der letzten Abfrage: appdienst, aus und sqldienst stehen, dann zwei.
    assert page.count('<span class="pill">gestoppt</span>') == 3
    set_status(world, 2, "sqldienst", "Running")
    assert world.client.get(TREE).text.count('<span class="pill">gestoppt</span>') == 2


def test_a_restart_names_services_of_other_servers(world: World) -> None:
    form = "/systems/systems/2/control/restart"
    assert "Abhängige Dienste" not in world.client.get(form).text
    assert depend(world, "db01/sqldienst").status_code == 303
    page = world.client.get(form).text
    assert "Abhängige Dienste" in page
    assert "appdienst <span" in page
    assert "(braucht sqldienst)" in page
    # Der eigene Server nennt nur fremde Dienste.
    assert "Abhängige Dienste" not in world.client.get("/systems/systems/1/control/restart").text


def test_reading_the_graph(world: World) -> None:
    assert depend(world, "db01/sqldienst").status_code == 303
    graph = DependencyReader(Database(world.settings.database_path)).graph()
    assert graph.roots() == [(1, "appdienst")]
    assert [server for _, server in graph.servers()] == sorted(
        server for _, server in graph.servers()
    )
    (found,) = graph.dependents_elsewhere(2)
    assert (found.system_id, found.name, found.needs) == (1, "appdienst", "sqldienst")
    assert graph.dependents_elsewhere(1) == []


def test_a_deep_chain_is_cut_and_indirect_dependents_count() -> None:
    graph = Graph()
    count = MAX_DEPTH + 3
    for number in range(count):
        graph.nodes[(number, "d")] = Node(number, f"s{number:02}", "d")
    for number in range(count - 1):
        graph.needs[(number, "d")] = [(number + 1, "d")]
        graph.needed_by[(number + 1, "d")] = [(number, "d")]
    tree = graph.tree((0, "d"))
    assert tree is not None
    assert tree.size == MAX_DEPTH + 1
    deepest = tree
    while deepest.children:
        (deepest,) = deepest.children
    assert deepest.cut
    # Vom letzten Server hängen alle anderen ab, auch über Zwischenschritte.
    assert len(graph.dependents_elsewhere(count - 1)) == count - 1
    assert graph.tree((99, "d")) is None
