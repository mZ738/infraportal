"""Seit 3.47.0: Jede Aufgabe hat eine verantwortliche Person.

Vorgabe ist, wer anlegt; „Niemand“ gibt es auf keinem Weg mehr. Aufgaben aus dem Altbestand
ohne Person bleiben sichtbar gekennzeichnet („ohne Verantwortlichen“), bis jemand sie zuweist.
Aufgaben eines gesperrten Benutzers bleiben bei ihm und tragen „gesperrt“.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import load_settings
from infraportal.db import to_db_timestamp, utc_now

from ..conftest import base_env, make_client
from .helpers import World, add_helper, add_task, as_user, build_world, task_form

BOARD = "/tasks/board?team=Betrieb"


@pytest.fixture
def world(tmp_path: Path) -> Iterator[tuple[TestClient, World]]:
    settings = load_settings(base_env(tmp_path))
    with make_client(settings) as client:
        yield client, build_world(settings)


def radio(page: str, user_id: int) -> str:
    found = re.search(rf'<input type="radio" name="assignee" value="{user_id}"[^>]*>', page)
    assert found, user_id
    return found.group(0)


def test_new_form_preselects_whoever_creates(world) -> None:
    client, w = world
    as_user(client, "anna")
    page = client.get("/tasks/new?team=Betrieb").text
    assert "checked" in radio(page, w.ids["anna"])
    assert "checked" not in radio(page, w.ids["bert"])
    # „Niemand“ steht nicht mehr zur Wahl, das Feld heißt „Verantwortlich“.
    assert 'name="assignee" value=""' not in page
    assert "Niemand" not in page
    assert '<legend id="field-assignee">Verantwortlich</legend>' in page
    assert "vorgegeben ist, wer sie anlegt" in page
    # Eingeschränkte Benutzerin: in ihrem Sachgebiet ebenfalls vorgegeben.
    as_user(client, "carla")
    assert "checked" in radio(client.get("/tasks/new?team=Netz").text, w.ids["carla"])
    # Beim Bearbeiten bleibt, wer verantwortlich ist, nicht wer bearbeitet.
    task_id = add_task(w, "Fremd", team="Netz", assignee_id=w.ids["anna"])
    edit = client.get(f"/tasks/{task_id}/edit").text
    assert "checked" in radio(edit, w.ids["anna"])
    assert "checked" not in radio(edit, w.ids["carla"])


def test_person_is_required_when_creating(world) -> None:
    client, w = world
    token = as_user(client, "anna")
    answer = client.post("/tasks/new", data=task_form(token, assignee=""))
    assert answer.status_code == 400
    assert "Bitte die verantwortliche Person wählen." in answer.text
    # Hinweis und Meldung beschreiben die Gruppe; ohne Fehler nur der Hinweis.
    assert 'aria-describedby="field-assignee-hint field-assignee-error"' in answer.text
    assert '<p class="hint" id="field-assignee-hint">' in answer.text
    plain = client.get("/tasks/new?team=Betrieb").text
    assert '<fieldset class="people" aria-describedby="field-assignee-hint">' in plain
    assert '<fieldset class="people" aria-describedby="field-contributors-hint">' in plain
    assert "<title>Fehler: " in answer.text
    for bad in ("x", "-1", "9999999999", str(w.ids["dora"]), str(w.ids["emil"])):
        assert client.post("/tasks/new", data=task_form(token, assignee=bad)).status_code == 400
    with w.database.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 0
    answer = client.post("/tasks/new", data=task_form(token), follow_redirects=False)
    assert answer.status_code == 303


def test_saving_a_task_without_person_requires_choosing_one(world) -> None:
    client, w = world
    legacy = add_task(w, "Altbestand")
    token = as_user(client, "anna")
    form = client.get(f"/tasks/{legacy}/edit").text
    assert "Diese Aufgabe hat noch keine verantwortliche Person" in form
    assert not re.search(r'name="assignee" value="\d+"[^>]* checked', form)
    answer = client.post(f"/tasks/{legacy}/edit", data=task_form(token, assignee=""))
    assert answer.status_code == 400
    assert "Bitte die verantwortliche Person wählen." in answer.text
    task = w.tasks.get(legacy)
    assert task is not None
    assert (task.title, task.assignee_id) == ("Altbestand", None)
    answer = client.post(
        f"/tasks/{legacy}/edit",
        data=task_form(token, assignee=str(w.ids["bert"])),
        follow_redirects=False,
    )
    assert answer.status_code == 303
    task = w.tasks.get(legacy)
    assert task is not None
    assert task.assignee_id == w.ids["bert"]
    # Auch eine Aufgabe mit Person lässt sich nicht mehr auf „niemand“ stellen.
    assert (
        client.post(f"/tasks/{legacy}/edit", data=task_form(token, assignee="")).status_code == 400
    )
    task = w.tasks.get(legacy)
    assert task is not None
    assert task.assignee_id == w.ids["bert"]


def test_unassigning_is_refused_on_every_assignment_path(world) -> None:
    """Detailseite, „Ändern“ an Karte und Liste und das Ziehen im Board schicken alle an
    ``/assign``; ohne Person lehnt der Weg ab, mit jedem Rücksprung."""
    client, w = world
    task_id = add_task(w, "Patchen", assignee_id=w.ids["bert"])
    legacy = add_task(w, "Altbestand")
    token = as_user(client, "anna")
    for back in (f"/tasks/{task_id}", "/tasks/", BOARD, BOARD + "&view=kanban"):
        for value in ("", " ", "niemand", "0x1", "99999999999"):
            answer = client.post(
                f"/tasks/{task_id}/assign",
                data={"csrf_token": token, "assignee": value, "back": back},
                follow_redirects=False,
            )
            assert answer.status_code == 400, (back, value)
    # Wie das Skript beim Ziehen in eine Zeile ohne Person schicken würde.
    answer = client.post(f"/tasks/{task_id}/assign", data={"csrf_token": token, "back": BOARD})
    assert answer.status_code == 400
    assert client.post(f"/tasks/{legacy}/assign", data={"csrf_token": token}).status_code == 400
    task, old = w.tasks.get(task_id), w.tasks.get(legacy)
    assert task is not None
    assert old is not None
    assert (task.assignee_id, old.assignee_id) == (w.ids["bert"], None)
    assert [e.field for e in w.tasks.events(task_id)] == ["created"]
    # Die Formulare bieten „Niemand“ nicht an; ohne Person verlangen sie die Wahl.
    for page in (client.get(BOARD).text, client.get(f"/tasks/{task_id}").text):
        assert "Niemand" not in page
        assert f'<select id="assignee-{task_id}' in page
    own = client.get(f"/tasks/{legacy}").text
    assert f'<select id="assignee-{legacy}" name="assignee" required>' in own
    assert '<option value="" selected>Bitte wählen</option>' in own


def test_task_without_person_is_marked_until_someone_assigns_it(world) -> None:
    client, w = world
    legacy = add_task(w, "Altbestand")
    add_task(w, "Normal", assignee_id=w.ids["bert"])
    old = add_task(w, "Alt erledigt", status="erledigt")
    with w.database.transaction() as conn:
        conn.execute(
            "UPDATE tasks SET done_at = ? WHERE id = ?",
            (to_db_timestamp(utc_now() - timedelta(days=20)), old),
        )
    token = as_user(client, "anna")
    rows = client.get(BOARD).text
    # Eigene Zeile ganz oben, mit Symbol und Text.
    first = rows.index('<section class="person-row')
    assert rows[first:].startswith('<section class="person-row unassigned"')
    head = re.search(r'<h2 id="row-ohne" class="person-head">(.*?)</h2>', rows, re.S)
    assert head
    assert '<span class="flag-warn"><svg class="app-icon"' in head.group(1)
    assert "Ohne Verantwortlichen</span>" in head.group(1)
    assert "bitte über „Ändern“ an der Karte zuweisen" in head.group(1)
    assert rows.count('class="person-row unassigned"') == 1
    kanban = client.get(BOARD + "&view=kanban").text
    card = kanban[kanban.index(f'data-task="{legacy}"') :]
    card = card[: card.index("</article>")]
    assert 'data-person=""' in kanban
    assert "ohne Verantwortlichen</span>" in card
    # Wer zuweisen darf, sieht die Aufforderung über der Auswahl; die Marke daneben wäre
    # dieselbe Aussage ein zweites Mal.
    detail = client.get(f"/tasks/{legacy}").text
    assert "<strong>Ohne Verantwortlichen:</strong>" in detail
    assert "ohne Verantwortlichen</span>" not in detail
    assert "ohne Verantwortlichen</span>" in client.get("/tasks/archive").text
    # Nur-Lesen sieht die Kennzeichnung, aber keine Aufforderung zum Zuweisen.
    as_user(client, "bert")
    assert "bitte über „Ändern“" not in client.get(BOARD).text
    assert "ohne Verantwortlichen</span>" in client.get(f"/tasks/{legacy}").text
    # Zugewiesen: Die Zeile verschwindet.
    token = as_user(client, "anna")
    answer = client.post(
        f"/tasks/{legacy}/assign",
        data={"csrf_token": token, "assignee": str(w.ids["anna"]), "back": BOARD},
        follow_redirects=False,
    )
    assert answer.status_code == 303
    rows = client.get(BOARD).text
    assert "unassigned" not in rows
    assert "Ohne Verantwortlichen" not in rows
    events = w.tasks.events(legacy)
    assert (events[0].title, events[0].old_value, events[0].new_value) == (
        "Verantwortlich",
        "niemand",
        "anna",
    )


def test_tasks_of_a_disabled_user_stay_and_are_marked(world) -> None:
    client, w = world
    task_id = add_task(w, "Von emil", assignee_id=w.ids["emil"])
    add_helper(w, task_id, "anna")
    as_user(client, "anna")
    rows = client.get(BOARD).text
    head = re.search(rf'<h2 id="row-{w.ids["emil"]}" class="person-head">(.*?)</h2>', rows, re.S)
    assert head
    assert "<span>emil</span>" in head.group(1)
    assert re.search(r'<span class="flag-warn"><svg[^>]*>.*?</svg>gesperrt</span>', head.group(1))
    # In seine Zeile lässt sich nichts ziehen.
    assert f'data-person="{w.ids["emil"]}" data-person-label="emil">' in rows
    kanban = client.get(BOARD + "&view=kanban").text
    card = kanban[kanban.index(f'data-task="{task_id}"') :]
    assert "gesperrt</span>" in card[: card.index("</article>")]
    # Liste „Ich wirke mit“ und Detailseite.
    mine = client.get("/tasks/").text
    assert "Von emil" in mine
    assert "gesperrt</span>" in mine
    detail = client.get(f"/tasks/{task_id}").text
    assert "gesperrt</span>" in detail
    assert "(gesperrt)</option>" in detail
    task = w.tasks.get(task_id)
    assert task is not None
    assert task.assignee_id == w.ids["emil"]
    # Ein nicht gesperrter Benutzer trägt die Kennzeichnung nicht.
    other = add_task(w, "Von bert", assignee_id=w.ids["bert"])
    assert "gesperrt" not in client.get(f"/tasks/{other}").text
