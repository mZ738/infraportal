"""Seit 3.47.0 (Stufe 2): Karten im Board ziehen.

Das Skript (tasks/static/board.js) schickt dieselben Formulare wie „Ändern“ an der Karte an
dieselben Wege; die Rechte prüft allein der Server. Geprüft wird hier, was das Skript braucht
(Markierungen im Board, Antwort mit ``msg``) und dass die Wege so streng bleiben wie in Stufe 1.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import load_settings

from ..conftest import base_env, make_client
from .helpers import World, add_task, as_user, build_world

BOARD = "/tasks/board?team=Betrieb"


@pytest.fixture
def world(tmp_path: Path) -> Iterator[tuple[TestClient, World]]:
    settings = load_settings(base_env(tmp_path))
    with make_client(settings) as client:
        yield client, build_world(settings)


def card(page: str, task_id: int) -> str:
    found = re.search(rf'<article class="task-card[^"]*" data-task="{task_id}"[^>]*>', page)
    assert found, task_id
    return found.group(0)


def move(client: TestClient, token: str, task_id: int, action: str, **fields: str):
    return client.post(
        f"/tasks/{task_id}/{action}",
        data={"csrf_token": token, "back": BOARD, **fields},
        follow_redirects=False,
    )


def test_board_marks_lanes_and_cards_for_the_script(world) -> None:
    client, w = world
    task_id = add_task(w, "Karte", assignee_id=w.ids["anna"])
    as_user(client, "anna")
    for view in ("", "&view=kanban"):
        page = client.get(BOARD + view).text
        assert "data-board" in page
        assert 'data-can-assign="1"' in page
        assert re.search(r'<script src="/tasks/static/board\.js[^"]*" defer></script>', page)
        # Kein Skript-Text in der Seite (Content-Security-Policy: script-src 'self').
        assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", page)
        tag = card(page, task_id)
        assert 'data-movable="1"' in tag
        assert 'data-status="offen"' in tag
        assert f'data-person="{w.ids["anna"]}"' in tag
        assert 'class="drag-hint" hidden' in page or 'drag-hint" hidden' in page
        assert 'id="board-live" class="board-live" role="status" aria-live="polite"' in page
    rows = client.get(BOARD).text
    # Keine Zeile ohne Person, solange jede Aufgabe eine verantwortliche Person hat.
    assert 'data-person=""' not in rows
    add_task(w, "Altbestand")
    rows = client.get(BOARD).text
    # In die Zeile „Ohne Verantwortlichen“ lässt sich nichts ziehen (nicht wählbar).
    assert 'data-person="" data-person-label="Ohne Verantwortlichen">' in rows
    kanban = client.get(BOARD + "&view=kanban").text
    assert "data-person-label" not in kanban
    script = client.get("/tasks/static/board.js")
    assert script.status_code == 200
    assert "javascript" in script.headers["content-type"]


def test_viewer_may_move_only_own_cards_and_only_their_status(world) -> None:
    client, w = world
    own = add_task(w, "Meine", assignee_id=w.ids["bert"])
    other = add_task(w, "Fremd", assignee_id=w.ids["anna"])
    token = as_user(client, "bert")
    page = client.get(BOARD).text
    assert "data-can-assign" not in page
    assert 'data-movable="1"' in card(page, own)
    assert "data-movable" not in card(page, other)
    # Eigene Karte in eine andere Spalte: erlaubt, zurück aufs Board mit Meldung.
    answer = move(client, token, own, "status", status="in_arbeit", waiting_for="")
    assert answer.status_code == 303
    assert answer.headers["location"] == BOARD + "&msg=status"
    # Fremde Karte oder andere Person: verweigert, nichts geändert.
    assert move(client, token, other, "status", status="erledigt").status_code == 403
    assert move(client, token, own, "assign", assignee=str(w.ids["anna"])).status_code == 403
    mine, foreign = w.tasks.get(own), w.tasks.get(other)
    assert mine is not None
    assert foreign is not None
    assert (mine.status, mine.assignee_id) == ("in_arbeit", w.ids["bert"])
    assert foreign.status == "offen"


def test_user_moves_status_and_person_like_the_script_does(world) -> None:
    client, w = world
    task_id = add_task(w, "Karte", assignee_id=w.ids["anna"])
    token = as_user(client, "anna")
    answer = move(client, token, task_id, "assign", assignee=str(w.ids["bert"]))
    assert answer.headers["location"] == BOARD + "&msg=assigned"
    followed = client.post(
        f"/tasks/{task_id}/status",
        data={"csrf_token": token, "back": BOARD, "status": "wartet", "waiting_for": ""},
    )
    # board.js erkennt den Erfolg an ?msg=… in der Adresse nach der Weiterleitung.
    assert followed.status_code == 200
    assert str(followed.url).endswith("&msg=status")
    task = w.tasks.get(task_id)
    assert task is not None
    assert (task.status, task.assignee_id) == ("wartet", w.ids["bert"])
    # Zeile einer Person, die im Sachgebiet nicht wählbar ist (carla: Netz): abgelehnt.
    assert move(client, token, task_id, "assign", assignee=str(w.ids["carla"])).status_code == 400
    # Ohne CSRF-Token nichts.
    answer = client.post(
        f"/tasks/{task_id}/status", data={"status": "offen", "back": BOARD}, follow_redirects=False
    )
    assert answer.status_code == 403


def test_team_restriction_hides_foreign_cards_from_moving(world) -> None:
    client, w = world
    task_id = add_task(w, "Betrieb", assignee_id=w.ids["anna"])
    token = as_user(client, "carla")  # Benutzer, eingeschränkt auf Netz
    assert move(client, token, task_id, "status", status="erledigt").status_code == 404
    assert move(client, token, task_id, "assign", assignee=str(w.ids["carla"])).status_code == 404
    task = w.tasks.get(task_id)
    assert task is not None
    assert (task.status, task.assignee_id) == ("offen", w.ids["anna"])
