"""Seit 3.47.0: Fortschritt einer Aufgabe in Prozent.

Mit Checkliste rechnet das Portal ihn daraus (das Feld ist gesperrt), ohne Checkliste setzt man
ihn von Hand in Zehnerschritten. Erledigt zählt immer als 100 %, nach dem Wiederöffnen gilt
wieder der gesetzte oder gerechnete Wert. Wer ihn ändern darf, prüft die Matrix in
``test_mitwirkende.py``.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from infraportal.config import load_settings
from infraportal.db import utc_now
from infraportal.tasks.models import FIELD_PROGRESS, PROGRESS_CHOICES, STATUS_DONE, percent_of
from infraportal.tasks.notify import Message, TaskNotifier

from ..conftest import base_env, make_client
from .helpers import World, add_helper, add_task, as_user, build_world

MONDAY_7 = datetime(2026, 12, 7, 6, 0, tzinfo=UTC)
TODAY = date(2026, 12, 7)


@pytest.fixture
def world(tmp_path: Path) -> Iterator[tuple[TestClient, World]]:
    settings = load_settings(base_env(tmp_path))
    with make_client(settings) as client:
        yield client, build_world(settings)


def post(client: TestClient, token: str, path: str, **data: str):
    return client.post(path, data={"csrf_token": token, **data}, follow_redirects=False)


def moves(world: World, task_id: int) -> list[tuple[str, str, str]]:
    """Einträge „Fortschritt“ im Verlauf, älteste zuerst: wer, von, nach."""
    return [
        (event.actor, event.old_value, event.new_value)
        for event in reversed(world.tasks.events(task_id))
        if event.field == FIELD_PROGRESS
    ]


def audit(world: World) -> list[tuple[str, str]]:
    with closing(sqlite3.connect(world.settings.database_path)) as conn:
        return conn.execute(
            "SELECT action, target FROM audit_log WHERE action = 'Aufgabe: Fortschritt ändern'"
            " ORDER BY id"
        ).fetchall()


def bars(page: str) -> list[tuple[str, str]]:
    """Alle Balken der Seite: Wert des ``<progress>`` und die Zahl daneben."""
    return re.findall(
        r'<progress max="100" value="(\d+)" aria-label="[^"]*"></progress>'
        r'<span class="progress-num">(\d+) %</span>',
        page,
    )


def shown(world: World, task_id: int) -> int:
    task = world.tasks.get(task_id)
    assert task is not None
    return task.percent


# --- Rechnen --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("total", "done", "expected"),
    [
        (4, 2, 50),
        (3, 1, 33),
        (3, 2, 67),
        (8, 1, 13),
        (8, 3, 38),
        (6, 1, 17),
        (1, 0, 0),
        (7, 7, 100),
    ],
)
def test_checklist_decides_and_rounds_half_up(total: int, done: int, expected: int) -> None:
    # Der von Hand gesetzte Wert (hier 90) zählt nicht, solange es eine Checkliste gibt.
    assert percent_of("offen", 90, total, done) == expected


def test_done_is_always_100_and_without_checklist_the_stored_value_counts() -> None:
    assert percent_of(STATUS_DONE, 0, 0, 0) == 100
    assert percent_of(STATUS_DONE, 30, 4, 1) == 100
    assert percent_of("in_arbeit", 30, 0, 0) == 30
    assert percent_of("wartet", 0, 0, 0) == 0
    assert tuple(range(0, 101, 10)) == PROGRESS_CHOICES


# --- Von Hand -------------------------------------------------------------------------------------


def test_manual_progress_in_steps_of_ten(world) -> None:
    client, w = world
    task_id = add_task(w, "Patchen", assignee_id=w.ids["anna"])
    token = as_user(client, "anna")
    page = client.get(f"/tasks/{task_id}").text
    select = re.search(r'<select id="field-progress"[^>]*>(.*?)</select>', page, re.S)
    assert select is not None
    assert "disabled" not in select.group(0).split(">")[0]
    assert re.findall(r'<option value="(\d+)"', select.group(1)) == [
        str(v) for v in PROGRESS_CHOICES
    ]
    assert '<option value="0" selected>0 %</option>' in select.group(1)

    answer = post(client, token, f"/tasks/{task_id}/progress", progress="40")
    assert answer.status_code == 303
    assert "msg=progress" in answer.headers["location"]
    assert "progress_" not in answer.headers["location"]
    assert shown(w, task_id) == 40
    page = client.get(answer.headers["location"]).text
    assert "Der Fortschritt wurde gespeichert." in page
    assert '<option value="40" selected>40 %</option>' in page
    assert ("40", "40") in bars(page)
    # Derselbe Wert noch einmal: kein zweiter Eintrag.
    assert post(client, token, f"/tasks/{task_id}/progress", progress="40").status_code == 303
    post(client, token, f"/tasks/{task_id}/progress", progress="100")
    assert moves(w, task_id) == [("anna", "0 %", "40 %"), ("anna", "40 %", "100 %")]
    assert audit(w) == [
        ("Aufgabe: Fortschritt ändern", f"#{task_id}: 0 % → 40 %"),
        ("Aufgabe: Fortschritt ändern", f"#{task_id}: 40 % → 100 %"),
    ]
    # 100 % von Hand erledigt die Aufgabe nicht.
    task = w.tasks.get(task_id)
    assert task is not None
    assert task.status == "offen"
    # Der Verlauf nennt das Feld beim Namen.
    assert "Fortschritt" in client.get(f"/tasks/{task_id}").text


@pytest.mark.parametrize("value", ["45", "5", "110", "-10", "", "viel", "1e1", "10.0"])
def test_other_values_are_refused(world, value: str) -> None:
    client, w = world
    task_id = add_task(w, "Patchen", assignee_id=w.ids["anna"])
    token = as_user(client, "anna")
    answer = post(client, token, f"/tasks/{task_id}/progress", progress=value)
    assert answer.status_code == 400
    assert shown(w, task_id) == 0
    assert moves(w, task_id) == []


def test_database_refuses_values_outside_the_steps(world) -> None:
    _, w = world
    task_id = add_task(w, "Patchen", assignee_id=w.ids["anna"])
    with closing(sqlite3.connect(w.settings.database_path)) as conn:
        for value in (45, 110, -10):
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute("UPDATE tasks SET progress = ? WHERE id = ?", (value, task_id))


# --- Mit Checkliste -------------------------------------------------------------------------------


def test_with_checklist_the_field_is_locked_and_the_value_computed(world) -> None:
    client, w = world
    task_id = add_task(w, "Umzug", assignee_id=w.ids["anna"])
    token = as_user(client, "anna")
    post(client, token, f"/tasks/{task_id}/progress", progress="30")
    for text in ("Eins", "Zwei", "Drei", "Vier"):
        post(client, token, f"/tasks/{task_id}/checklist", text=text)
    # Der erste Punkt löst den Wert von Hand ab: 0 von 1 erledigt.
    assert shown(w, task_id) == 0
    items = w.tasks.checklist(task_id)
    for item in items[:2]:
        post(client, token, f"/tasks/{task_id}/checklist/{item.id}/toggle")
    assert shown(w, task_id) == 50

    page = client.get(f"/tasks/{task_id}").text
    # Mit Checkliste gibt es kein Feld mehr, das nur
    # gesperrt wäre; im Kopf steht der Wert mit „aus der Checkliste“.
    assert '<select id="field-progress"' not in page
    assert f'action="/tasks/{task_id}/progress"' not in page
    assert "aus der Checkliste" in page
    assert 'Checkliste <span class="muted">(2/4)</span>' in page
    assert ("50", "50") in bars(page)

    # Wer trotzdem sendet, bekommt den Hinweis, gespeichert wird nichts.
    answer = post(client, token, f"/tasks/{task_id}/progress", progress="80")
    assert answer.status_code == 303
    assert "msg=progress_locked" in answer.headers["location"]
    task = w.tasks.get(task_id)
    assert task is not None
    assert (task.progress, task.percent, task.progress_computed) == (30, 50, True)

    # Jede Änderung der Checkliste, die den Wert bewegt, steht im Verlauf.
    post(client, token, f"/tasks/{task_id}/checklist/{items[2].id}/toggle")
    post(client, token, f"/tasks/{task_id}/checklist/{items[3].id}/delete")
    assert moves(w, task_id) == [
        ("anna", "0 %", "30 %"),
        ("anna", "30 %", "0 %"),
        ("anna", "0 %", "25 %"),
        ("anna", "25 %", "50 %"),
        ("anna", "50 %", "75 %"),
        ("anna", "75 %", "100 %"),
    ]
    # Ohne Checkliste gilt wieder der Wert von Hand.
    for item in w.tasks.checklist(task_id):
        post(client, token, f"/tasks/{task_id}/checklist/{item.id}/delete")
    task = w.tasks.get(task_id)
    assert task is not None
    assert (task.percent, task.progress_computed) == (30, False)
    assert moves(w, task_id)[-1] == ("anna", "100 %", "30 %")


# --- Erledigt -------------------------------------------------------------------------------------


def test_done_shows_100_and_reopening_the_value_from_before(world) -> None:
    client, w = world
    manual = add_task(w, "Von Hand", assignee_id=w.ids["anna"])
    listed = add_task(w, "Mit Liste", assignee_id=w.ids["anna"])
    w.tasks.add_item(listed, "Eins", now=utc_now())
    w.tasks.add_item(listed, "Zwei", now=utc_now())
    w.tasks.add_item(listed, "Drei", now=utc_now())
    w.tasks.toggle_item(listed, w.tasks.checklist(listed)[0].id, now=utc_now())
    token = as_user(client, "anna")
    post(client, token, f"/tasks/{manual}/progress", progress="20")
    assert (shown(w, manual), shown(w, listed)) == (20, 33)

    for task_id in (manual, listed):
        post(client, token, f"/tasks/{task_id}/status", status="erledigt")
        assert shown(w, task_id) == 100
        page = client.get(f"/tasks/{task_id}").text
        assert ("100", "100") in bars(page)
        assert "erledigt zählt als 100 %" in page
        assert '<select id="field-progress"' not in page
    # Der gesetzte Wert bleibt gespeichert, von Hand ändern geht bei „erledigt“ nicht.
    answer = post(client, token, f"/tasks/{manual}/progress", progress="60")
    assert "msg=progress_done" in answer.headers["location"]
    task = w.tasks.get(manual)
    assert task is not None
    assert (task.progress, task.percent) == (20, 100)

    for task_id, back in ((manual, 20), (listed, 33)):
        post(client, token, f"/tasks/{task_id}/status", status="offen")
        assert shown(w, task_id) == back


def test_successor_starts_at_zero(world) -> None:
    client, w = world
    manual = add_task(w, "Wöchentlich", assignee_id=w.ids["anna"], due_on=TODAY,
                      recurrence="woechentlich")  # fmt: skip
    listed = add_task(w, "Monatlich", assignee_id=w.ids["anna"], due_on=TODAY,
                      recurrence="monatlich")  # fmt: skip
    w.tasks.add_item(listed, "Eins", now=utc_now())
    w.tasks.toggle_item(listed, w.tasks.checklist(listed)[0].id, now=utc_now())
    token = as_user(client, "anna")
    post(client, token, f"/tasks/{manual}/progress", progress="70")
    for task_id in (manual, listed):
        answer = post(client, token, f"/tasks/{task_id}/status", status="erledigt")
        assert "msg=recurred" in answer.headers["location"]
        successor = w.tasks.successor(task_id)
        assert successor is not None
        assert (successor.progress, successor.percent) == (0, 0)
        assert moves(w, successor.id) == []
    follower = w.tasks.successor(listed)
    assert follower is not None
    assert (follower.items_total, follower.items_done) == (1, 0)


# --- Anzeige --------------------------------------------------------------------------------------


def test_bar_with_number_on_card_in_my_tasks_and_for_contributors(world) -> None:
    client, w = world
    anna, bert = w.ids["anna"], w.ids["bert"]
    own = add_task(w, "Eigene", assignee_id=anna)
    helping = add_task(w, "Hilft", assignee_id=bert)
    add_helper(w, helping, "anna")
    w.tasks.add_item(helping, "Eins", now=utc_now())
    w.tasks.add_item(helping, "Zwei", now=utc_now())
    w.tasks.add_item(helping, "Drei", now=utc_now())
    w.tasks.toggle_item(helping, w.tasks.checklist(helping)[0].id, now=utc_now())
    token = as_user(client, "anna")
    post(client, token, f"/tasks/{own}/progress", progress="70")

    mine = client.get("/tasks/").text
    assert bars(mine) == [("70", "70"), ("33", "33")]
    assert 'aria-label="Fortschritt von „Eigene“: 70 Prozent"' in mine
    assert "<th>Fortschritt</th>" in mine or '<th scope="col">Fortschritt</th>' in mine
    # Mit Checkliste steht dahinter, wie viele Punkte erledigt sind.
    assert "(1/3)" in mine

    for view in ("", "&view=status"):
        board = client.get(f"/tasks/board?team=Betrieb{view}").text
        assert sorted(bars(board)) == [("33", "33"), ("70", "70")], view
    # Kein Durchschnitt je Person: Die Zeile nennt nur die Zahl der Aufgaben.
    assert "Durchschnitt" not in client.get("/tasks/board?team=Betrieb").text


# --- Tagesübersicht -------------------------------------------------------------------------------


class Sent:
    def __init__(self) -> None:
        self.calls: list[tuple[int, Message]] = []

    def __call__(self, user_id: int, message: Message) -> bool:
        self.calls.append((user_id, message))
        return True


def test_digest_lines_carry_the_percentage(world) -> None:
    _, w = world
    anna, bert = w.ids["anna"], w.ids["bert"]
    half = add_task(w, "Halb", assignee_id=anna, due_on=TODAY, priority="hoch")
    add_task(w, "Noch nichts", assignee_id=anna, due_on=TODAY)
    helping = add_task(w, "Hilft", assignee_id=bert, due_on=TODAY)
    add_helper(w, helping, "anna")
    task = w.tasks.get(half)
    assert task is not None
    w.tasks.set_progress(task, 50, actor="anna", now=utc_now())
    w.tasks.add_item(helping, "Eins", now=utc_now())
    w.tasks.add_item(helping, "Zwei", now=utc_now())
    w.tasks.add_item(helping, "Drei", now=utc_now())
    for item in w.tasks.checklist(helping)[:2]:
        w.tasks.toggle_item(helping, item.id, now=utc_now())
    sent = Sent()
    TaskNotifier(
        w.database,
        w.tasks,
        send=sent,
        targets=lambda: {anna},
        zone=ZoneInfo("Europe/Berlin"),
        daily_time="07:00",
        base_url="https://portal.example.test",
    ).run_due(MONDAY_7)
    sections = {s.title: [line.text for line in s.lines] for s in sent.calls[0][1].sections}
    assert sections["Heute fällig"] == [
        "Halb (Betrieb), 50 %, Priorität hoch",
        "Noch nichts (Betrieb)",
    ]
    assert any(
        line.startswith("Hilft (Betrieb), verantwortlich: bert, heute fällig")
        and line.endswith(", 67 %")
        for line in sections["Ich wirke mit"]
    )
