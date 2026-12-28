"""Seit 3.63.0: „Meine Aufgaben“ auch als Kanban, nur mit den eigenen Aufgaben."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import load_settings
from infraportal.db import to_db_timestamp, utc_now

from ..conftest import base_env, make_client
from .helpers import World, add_task, as_user, build_world


@pytest.fixture
def world(tmp_path: Path) -> Iterator[tuple[TestClient, World]]:
    settings = load_settings(base_env(tmp_path))
    with make_client(settings) as client:
        yield client, build_world(settings)


def lane(page: str, status: str) -> str:
    """Der Text einer Spalte des Kanbans."""
    start = page.index(f'data-status="{status}" data-status-title')
    end = page.find('<section class="lane"', start)
    return page[start : end if end != -1 else page.index("</div>\n</div>", start)]


def test_list_stays_the_default_and_offers_the_switch(world) -> None:
    client, w = world
    add_task(w, "Meine offene", assignee_id=w.ids["anna"])
    as_user(client, "anna")
    page = client.get("/tasks/").text
    assert 'href="/tasks/" aria-current="page">Liste</a>' in page
    assert 'href="/tasks/?view=kanban">Kanban</a>' in page
    assert "data-board" not in page
    assert "board.js" not in page
    assert 'class="data mine"' in page
    # Ein unbekannter Wert ist die Liste.
    assert "data-board" not in client.get("/tasks/?view=quer").text


def test_kanban_shows_only_own_tasks_by_status_from_all_teams(world) -> None:
    client, w = world
    add_task(w, "Offen im Betrieb", assignee_id=w.ids["anna"])
    add_task(w, "Läuft im Netz", team="Netz", assignee_id=w.ids["anna"], status="in_arbeit")
    add_task(w, "Wartet", assignee_id=w.ids["anna"], status="wartet", waiting_for="Lieferung")
    add_task(w, "Fremde Aufgabe", assignee_id=w.ids["bert"])
    as_user(client, "anna")
    page = client.get("/tasks/?view=kanban").text
    assert 'href="/tasks/?view=kanban" aria-current="page">Kanban</a>' in page
    assert "data-board" in page
    assert "board.js" in page
    assert 'class="data mine"' not in page
    assert "Offen im Betrieb" in lane(page, "offen")
    assert "Läuft im Netz" in lane(page, "in_arbeit")
    assert "Wartet" in lane(page, "wartet")
    assert "wartet auf: Lieferung" in lane(page, "wartet")
    assert "keine" in lane(page, "erledigt")
    assert "Fremde Aufgabe" not in page
    # Karte mit Sachgebiet, ohne Zuweisen; der Status lässt sich ändern.
    assert '<span class="person">Netz</span>' in lane(page, "in_arbeit")
    assert "/assign" not in page
    assert "data-movable" in page
    assert 'Meine Aufgaben <span class="muted">(3)</span>' in page


def test_kanban_keeps_done_tasks_for_14_days(world) -> None:
    client, w = world
    add_task(w, "Gerade erledigt", assignee_id=w.ids["anna"], status="erledigt")
    old = add_task(w, "Lange erledigt", assignee_id=w.ids["anna"], status="erledigt")
    with w.database.transaction() as conn:
        conn.execute(
            "UPDATE tasks SET done_at = ? WHERE id = ?",
            (to_db_timestamp(utc_now() - timedelta(days=15)), old),
        )
    as_user(client, "anna")
    page = client.get("/tasks/?view=kanban").text
    assert "Gerade erledigt" in lane(page, "erledigt")
    assert "Lange erledigt" not in page
    # Die Zahl in der Überschrift zählt weiter nur die nicht erledigten.
    assert 'Meine Aufgaben <span class="muted">(0)</span>' in page
    assert "Gerade erledigt" not in client.get("/tasks/").text


def test_status_change_from_the_kanban_returns_to_it(world) -> None:
    client, w = world
    task_id = add_task(w, "Zum Schieben", assignee_id=w.ids["bert"])
    # bert: Nur-Lesen, aber verantwortlich.
    token = as_user(client, "bert")
    page = client.get("/tasks/?view=kanban").text
    assert "data-movable" in page
    assert 'name="back" value="/tasks/?view=kanban"' in page
    answer = client.post(
        f"/tasks/{task_id}/status",
        data={"csrf_token": token, "status": "in_arbeit", "back": "/tasks/?view=kanban"},
        follow_redirects=False,
    )
    assert answer.status_code == 303
    assert answer.headers["location"].startswith("/tasks/?view=kanban")
    assert "Zum Schieben" in lane(client.get("/tasks/?view=kanban").text, "in_arbeit")


def test_contributing_section_stays_a_list_in_both_views(world) -> None:
    client, w = world
    task_id = add_task(w, "Hilfe für Dora", assignee_id=w.ids["dora"])
    task = w.tasks.get(task_id)
    assert task is not None
    w.tasks.add_contributor(
        task, w.ids["anna"], actor="admin", now=utc_now(), labels={}, actor_id=w.ids["admin"]
    )
    as_user(client, "anna")
    for path in ("/tasks/", "/tasks/?view=kanban"):
        page = client.get(path).text
        assert 'id="ich-wirke-mit"' in page, path
        assert "Hilfe für Dora" in page, path
    kanban = client.get("/tasks/?view=kanban").text
    assert "Hilfe für Dora" not in kanban[: kanban.index('id="ich-wirke-mit"')]


def test_kanban_follows_the_team_restriction(world) -> None:
    client, w = world
    # carla ist auf Netz eingeschränkt; eine Aufgabe im Betrieb, die ihr zugewiesen blieb,
    # sieht sie nicht.
    add_task(w, "Netzaufgabe", team="Netz", assignee_id=w.ids["carla"])
    add_task(w, "Betriebsaufgabe", team="Betrieb", assignee_id=w.ids["carla"])
    as_user(client, "carla")
    page = client.get("/tasks/?view=kanban").text
    assert "Netzaufgabe" in page
    assert "Betriebsaufgabe" not in page
