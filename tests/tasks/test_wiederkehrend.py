"""Seit 3.47.0 (Stufe 4): wiederkehrende Aufgaben.

Wiederholung täglich, wöchentlich oder monatlich; beim Erledigen entsteht in derselben
Transaktion genau eine Folgeaufgabe mit der nächsten Fälligkeit (docs/aufgaben.md). Die Takte
seit 3.72.0 (werktags, alle zwei Wochen, jährlich) prüft ``test_takte.py``.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from infraportal import teamscope
from infraportal.config import load_settings
from infraportal.db import utc_now
from infraportal.tasks.models import Task, TaskInput
from infraportal.tasks.notify import Message, TaskNotifier
from infraportal.tasks.recurrence import (
    RECUR_DAILY,
    RECUR_MONTHLY,
    RECUR_WEEKLY,
    month_day,
    next_due,
)
from infraportal.web import apps as web_apps

from ..conftest import base_env, make_client
from .helpers import World, add_task, as_user, build_world, day, give_receiver, task_form

BERLIN = ZoneInfo("Europe/Berlin")


@pytest.fixture
def world(tmp_path: Path) -> Iterator[tuple[TestClient, World]]:
    settings = load_settings(base_env(tmp_path))
    with make_client(settings) as client:
        yield client, build_world(settings)


def today(world: World) -> date:
    return utc_now().astimezone(world.settings.display_timezone).date()


def all_tasks(world: World) -> list[Task]:
    with world.database.connect() as conn:
        ids = [row[0] for row in conn.execute("SELECT id FROM tasks ORDER BY id")]
    found = [world.tasks.get(task_id) for task_id in ids]
    return [task for task in found if task is not None]


def successors(world: World, task_id: int) -> list[Task]:
    return [task for task in all_tasks(world) if task.follows_id == task_id]


def set_status(client: TestClient, token: str, task_id: int, status: str, back: str = ""):
    return client.post(
        f"/tasks/{task_id}/status",
        data={"csrf_token": token, "status": status, "waiting_for": "", "back": back},
        follow_redirects=False,
    )


def audit(world: World) -> list[tuple[str, str]]:
    with closing(sqlite3.connect(world.settings.database_path)) as conn:
        return conn.execute(
            "SELECT action, target FROM audit_log WHERE action LIKE 'Aufgabe%' ORDER BY id"
        ).fetchall()


# --- Rechnung mit dem Datum ---------------------------------------------------------------------


def test_each_interval_adds_its_step_to_the_old_due_date() -> None:
    now = date(2026, 12, 7)
    assert next_due(date(2026, 12, 7), RECUR_DAILY, now) == date(2026, 12, 8)
    assert next_due(date(2026, 12, 7), RECUR_WEEKLY, now) == date(2026, 12, 14)
    assert next_due(date(2026, 12, 7), RECUR_MONTHLY, now) == date(2027, 1, 7)
    # Vor der Fälligkeit erledigt: Der Takt hängt an der Fälligkeit, nicht am Tag des Erledigens.
    assert next_due(date(2026, 12, 10), RECUR_DAILY, now) == date(2026, 12, 11)
    assert next_due(date(2026, 12, 10), RECUR_WEEKLY, now) == date(2026, 12, 17)
    assert next_due(date(2026, 12, 31), RECUR_MONTHLY, now) == date(2027, 1, 31)
    # Einen Tag überfällig erledigt: täglich ist morgen, wöchentlich bleibt im Takt.
    assert next_due(date(2026, 12, 6), RECUR_DAILY, now) == date(2026, 12, 8)
    assert next_due(date(2026, 12, 6), RECUR_WEEKLY, now) == date(2026, 12, 13)
    with pytest.raises(ValueError, match="Unbekannte Wiederholung"):
        next_due(now, "stuendlich", now)


def test_monthly_clamps_to_the_last_day_and_knows_leap_years() -> None:
    assert month_day(2026, 2, 31) == date(2026, 2, 28)
    assert month_day(2028, 2, 31) == date(2028, 2, 29)
    assert month_day(2026, 4, 31) == date(2026, 4, 30)
    # 31.01. → 28.02. (2026) bzw. 29.02. (Schaltjahr 2028).
    assert next_due(date(2026, 1, 31), RECUR_MONTHLY, date(2026, 1, 31)) == date(2026, 2, 28)
    assert next_due(date(2028, 1, 31), RECUR_MONTHLY, date(2028, 1, 31)) == date(2028, 2, 29)
    assert next_due(date(2028, 1, 30), RECUR_MONTHLY, date(2028, 1, 30)) == date(2028, 2, 29)
    # Der gewünschte Tag bleibt: nach dem gekürzten Februar wieder der 31.
    assert next_due(date(2026, 2, 28), RECUR_MONTHLY, date(2026, 2, 28), 31) == date(2026, 3, 31)
    assert next_due(date(2026, 3, 31), RECUR_MONTHLY, date(2026, 3, 31), 31) == date(2026, 4, 30)
    # Ohne gemerkten Tag zählt der Tag der alten Fälligkeit.
    assert next_due(date(2026, 2, 28), RECUR_MONTHLY, date(2026, 2, 28)) == date(2026, 3, 28)
    # Über den Jahreswechsel.
    assert next_due(date(2026, 12, 31), RECUR_MONTHLY, date(2026, 12, 31), 31) == date(2027, 1, 31)


def test_long_overdue_catches_up_to_the_first_date_after_today() -> None:
    now = date(2026, 12, 7)  # Montag
    assert next_due(date(2026, 9, 1), RECUR_DAILY, now) == date(2026, 12, 8)
    # Wöchentlich bleibt am Wochentag der alten Fälligkeit (Dienstag).
    found = next_due(date(2026, 9, 1), RECUR_WEEKLY, now)
    assert found == date(2026, 12, 8)
    assert found.weekday() == date(2026, 9, 1).weekday()
    # Fällig genau heute zählt nicht als „nach heute“.
    assert next_due(date(2026, 11, 30), RECUR_WEEKLY, now) == date(2026, 12, 14)
    assert next_due(date(2026, 6, 15), RECUR_MONTHLY, now) == date(2026, 12, 15)
    assert next_due(date(2026, 6, 7), RECUR_MONTHLY, now) == date(2027, 1, 7)
    assert next_due(date(2026, 6, 5), RECUR_MONTHLY, now) == date(2027, 1, 5)
    assert next_due(date(2025, 1, 31), RECUR_MONTHLY, date(2026, 2, 10), 31) == date(2026, 2, 28)
    for recurrence in (RECUR_DAILY, RECUR_WEEKLY, RECUR_MONTHLY):
        for back in range(0, 800, 37):
            assert next_due(now - timedelta(days=back), recurrence, now) > now


# --- Formular -----------------------------------------------------------------------------------


def test_recurrence_needs_a_due_date_and_shows_the_error_at_the_field(world) -> None:
    client, w = world
    token = as_user(client, "anna")
    form = client.get("/tasks/new").text
    assert '<select id="field-recurrence" name="recurrence"' in form
    for title in ("keine", "täglich", "wöchentlich", "monatlich"):
        assert f">{title}</option>" in form
    assert '<option value="" selected>keine</option>' in form
    answer = client.post("/tasks/new", data=task_form(token, recurrence=RECUR_WEEKLY))
    assert answer.status_code == 400
    assert "Eine wiederkehrende Aufgabe braucht eine Fälligkeit" in answer.text
    assert 'id="field-due_on-error"' in answer.text
    assert f'<option value="{RECUR_WEEKLY}" selected>' in answer.text
    assert all_tasks(w) == []
    # Mit Datum; ein unbekannter Wert zählt als „keine“.
    due = today(w) + timedelta(days=2)
    data = task_form(token, recurrence=RECUR_WEEKLY, due_on=day(due))
    assert client.post("/tasks/new", data=data, follow_redirects=False).status_code == 303
    data = task_form(token, title="Unbekannt", recurrence="stuendlich")
    assert client.post("/tasks/new", data=data, follow_redirects=False).status_code == 303
    first, second = all_tasks(w)
    assert (first.recurrence, first.recurrence_day, first.recurs) == (RECUR_WEEKLY, None, True)
    assert (second.recurrence, second.recurs) == ("", False)
    # Bearbeiten: Datum entfernen geht nur ohne Wiederholung.
    answer = client.post(
        f"/tasks/{first.id}/edit", data=task_form(token, recurrence=RECUR_WEEKLY, due_on="")
    )
    assert answer.status_code == 400
    assert "Eine wiederkehrende Aufgabe braucht eine Fälligkeit" in answer.text
    edit = client.get(f"/tasks/{first.id}/edit").text
    assert f'<option value="{RECUR_WEEKLY}" selected>wöchentlich</option>' in edit


def test_monthly_remembers_the_day_until_due_date_or_recurrence_change(world) -> None:
    client, w = world
    token = as_user(client, "anna")
    data = task_form(token, recurrence=RECUR_MONTHLY, due_on="31.01.2030")
    client.post("/tasks/new", data=data, follow_redirects=False)
    task = all_tasks(w)[0]
    assert task.recurrence_day == 31
    # Speichern ohne Änderung an Datum und Wiederholung lässt den Tag stehen.
    with w.database.transaction() as conn:
        conn.execute("UPDATE tasks SET due_on = '2030-02-28' WHERE id = ?", (task.id,))
    same = task_form(token, title="Neuer Titel", recurrence=RECUR_MONTHLY, due_on="28.02.2030")
    client.post(f"/tasks/{task.id}/edit", data=same, follow_redirects=False)
    task = all_tasks(w)[0]
    assert (task.title, task.recurrence_day) == ("Neuer Titel", 31)
    # Neues Datum von Hand: Der Tag richtet sich danach.
    moved = task_form(token, recurrence=RECUR_MONTHLY, due_on="15.03.2030")
    client.post(f"/tasks/{task.id}/edit", data=moved, follow_redirects=False)
    assert all_tasks(w)[0].recurrence_day == 15
    weekly = task_form(token, recurrence=RECUR_WEEKLY, due_on="15.03.2030")
    client.post(f"/tasks/{task.id}/edit", data=weekly, follow_redirects=False)
    task = all_tasks(w)[0]
    assert (task.recurrence, task.recurrence_day) == (RECUR_WEEKLY, None)
    fields = [event.field for event in w.tasks.events(task.id)]
    assert fields.count("recurrence") == 1
    event = next(e for e in w.tasks.events(task.id) if e.field == "recurrence")
    assert (event.title, event.old_value, event.new_value) == (
        "Wiederholung",
        "monatlich",
        "wöchentlich",
    )


# --- Erledigen: genau eine Folgeaufgabe, auf jedem Weg ------------------------------------------


def recurring(
    w: World, title: str = "Sicherung prüfen", team: str = "Betrieb", **fields: object
) -> int:
    fields.setdefault("due_on", today(w))
    fields.setdefault("recurrence", RECUR_WEEKLY)
    return add_task(w, title, team, **fields)


@pytest.mark.parametrize(
    "back",
    ["", "/tasks/", "/tasks/board?team=Betrieb", "/tasks/board?team=Betrieb&view=kanban"],
    ids=["detail", "meine", "board", "kanban"],
)
def test_status_form_creates_exactly_one_successor(world, back: str) -> None:
    """Detailseite, Auswahl in „Meine Aufgaben“, „Ändern“ an der Karte und das Ziehen schicken
    alle dasselbe Formular an denselben Weg."""
    client, w = world
    task_id = recurring(w, assignee_id=w.ids["anna"], priority="hoch", tenants="Mandant A")
    token = as_user(client, "anna")
    answer = set_status(client, token, task_id, "erledigt", back)
    assert answer.status_code == 303
    assert "msg=recurred" in answer.headers["location"]
    (successor,) = successors(w, task_id)
    old = w.tasks.get(task_id)
    assert old is not None
    assert old.is_done
    assert old.recurred_at is not None
    assert not old.recurs
    assert (successor.status, successor.due_on) == ("offen", today(w) + timedelta(days=7))
    assert (successor.title, successor.team, successor.assignee_id) == (
        "Sicherung prüfen",
        "Betrieb",
        w.ids["anna"],
    )
    assert (successor.priority, successor.tenants, successor.recurrence) == (
        "hoch",
        "Mandant A",
        RECUR_WEEKLY,
    )
    assert successor.recurs
    assert len(all_tasks(w)) == 2
    assert ("Aufgabe: Folgeaufgabe anlegen", f"#{task_id} → #{successor.id}") in audit(w)
    page = client.get(answer.headers["location"]).text
    assert "Die Folgeaufgabe mit der nächsten Fälligkeit ist angelegt." in page


def test_edit_form_and_creating_as_done_create_one_successor_each(world) -> None:
    client, w = world
    task_id = recurring(w, recurrence=RECUR_DAILY)
    token = as_user(client, "anna")
    # Im selben Formular Wiederholung und Fälligkeit ändern und erledigen: Es zählt der neue Stand.
    due = today(w) + timedelta(days=3)
    data = task_form(
        token, title="Sicherung", status="erledigt", recurrence=RECUR_WEEKLY, due_on=day(due)
    )
    answer = client.post(f"/tasks/{task_id}/edit", data=data, follow_redirects=False)
    assert answer.headers["location"] == f"/tasks/{task_id}?msg=recurred"
    (successor,) = successors(w, task_id)
    assert (successor.title, successor.due_on) == ("Sicherung", due + timedelta(days=7))
    # Noch einmal speichern (bleibt erledigt): keine weitere.
    answer = client.post(f"/tasks/{task_id}/edit", data=data, follow_redirects=False)
    assert answer.headers["location"] == f"/tasks/{task_id}?msg=saved"
    assert len(all_tasks(w)) == 2
    # Gleich als erledigt angelegt.
    data = task_form(
        token, title="Nachtrag", status="erledigt", recurrence=RECUR_DAILY, due_on=day(today(w))
    )
    client.post("/tasks/new", data=data, follow_redirects=False)
    nachtrag = next(task for task in all_tasks(w) if task.title == "Nachtrag" and task.is_done)
    (follow,) = successors(w, nachtrag.id)
    assert (follow.status, follow.due_on) == ("offen", today(w) + timedelta(days=1))
    assert len(all_tasks(w)) == 4


def test_reopen_and_complete_again_creates_no_second_successor(world) -> None:
    client, w = world
    task_id = recurring(w)
    token = as_user(client, "anna")
    assert "msg=recurred" in set_status(client, token, task_id, "erledigt").headers["location"]
    for _ in range(2):
        assert "msg=status" in set_status(client, token, task_id, "offen").headers["location"]
        assert "msg=status" in set_status(client, token, task_id, "erledigt").headers["location"]
    assert len(successors(w, task_id)) == 1
    # Auch nicht, wenn die Folgeaufgabe inzwischen gelöscht ist.
    (successor,) = successors(w, task_id)
    client.post(f"/tasks/{successor.id}/delete", data={"csrf_token": token})
    set_status(client, token, task_id, "offen")
    set_status(client, token, task_id, "erledigt")
    assert [task.id for task in all_tasks(w)] == [task_id]
    page = client.get(f"/tasks/{task_id}").text
    assert "nicht mehr vorhanden oder für dich nicht sichtbar" in page
    # Die Folgeaufgabe selbst wiederholt sich weiter.
    other = recurring(w, "Andere")
    set_status(client, token, other, "erledigt")
    (second,) = successors(w, other)
    set_status(client, token, second.id, "erledigt")
    (third,) = successors(w, second.id)
    assert third.due_on == today(w) + timedelta(days=14)


def test_no_successor_without_recurrence_or_on_other_status_changes(world) -> None:
    client, w = world
    plain = add_task(w, "Einmalig", due_on=today(w))
    task_id = recurring(w)
    token = as_user(client, "anna")
    set_status(client, token, plain, "erledigt")
    for status in ("in_arbeit", "wartet", "offen"):
        assert "msg=status" in set_status(client, token, task_id, status).headers["location"]
    assert len(all_tasks(w)) == 2


def test_long_overdue_task_gets_one_successor_in_the_future(world) -> None:
    client, w = world
    due = today(w) - timedelta(days=100)
    task_id = recurring(w, due_on=due, recurrence=RECUR_DAILY)
    weekly = recurring(w, "Wöchentlich", due_on=due)
    token = as_user(client, "anna")
    set_status(client, token, task_id, "erledigt")
    set_status(client, token, weekly, "erledigt")
    (successor,) = successors(w, task_id)
    assert successor.due_on == today(w) + timedelta(days=1)
    (later,) = successors(w, weekly)
    assert later.due_on is not None
    assert today(w) < later.due_on <= today(w) + timedelta(days=7)
    assert later.due_on.weekday() == due.weekday()
    assert len(all_tasks(w)) == 4


def test_month_end_runs_through_the_repository(world) -> None:
    _, w = world
    now = datetime(2028, 1, 31, 9, 0, tzinfo=UTC)
    task_id = w.tasks.create(
        TaskInput(
            title="Monatsabschluss",
            team="Betrieb",
            due_on=date(2028, 1, 31),
            recurrence=RECUR_MONTHLY,
        ),
        actor="anna",
        now=now,
    )
    seen = []
    current = task_id
    for step in (date(2028, 1, 31), date(2028, 2, 29), date(2028, 3, 31)):
        task = w.tasks.get(current)
        assert task is not None
        new = w.tasks.set_status(task, "erledigt", "", actor="anna", now=now, today=step)
        assert new is not None
        follow = w.tasks.get(new)
        assert follow is not None
        assert follow.recurrence_day == 31
        seen.append(follow.due_on)
        current = new
    assert seen == [date(2028, 2, 29), date(2028, 3, 31), date(2028, 4, 30)]


# --- Was übernommen wird ------------------------------------------------------------------------


def test_checklist_is_copied_unticked_comments_tickets_and_history_are_not(world) -> None:
    client, w = world
    task_id = recurring(w, description="Siehe #systems/3 und #tasks/1")
    for text in ("Erstens", "Zweitens", "Drittens"):
        w.tasks.add_item(task_id, text, now=utc_now())
    items = w.tasks.checklist(task_id)
    w.tasks.toggle_item(task_id, items[0].id, now=utc_now())
    w.tasks.move_item(task_id, items[2].id, up=True, now=utc_now())
    w.tasks.add_comment(
        task_id, author_id=w.ids["anna"], author_name="anna", text="Erledigt mit #systems/9",
        now=utc_now(),
    )  # fmt: skip
    w.tasks.note_ticket(task_id, 4711, actor="anna", by="anna", now=utc_now())
    with w.database.transaction() as conn:
        conn.execute(
            "INSERT INTO ticket_orders (created_at, username, work_item_id, project, parent_id,"
            " path, title, tenants, assigned_to, task_id) VALUES ('2026-12-01T00:00:00Z', 'anna',"
            " 4711, 'Alpha', 1, 'Epic', 'Ticket', '', '', ?)",
            (task_id,),
        )
    token = as_user(client, "anna")
    set_status(client, token, task_id, "erledigt")
    (successor,) = successors(w, task_id)
    assert successor.description == "Siehe #systems/3 und #tasks/1"
    copied = w.tasks.checklist(successor.id)
    assert [(item.text, item.done) for item in copied] == [
        ("Erstens", False),
        ("Drittens", False),
        ("Zweitens", False),
    ]
    assert (successor.items_total, successor.items_done, successor.comments) == (3, 0, 0)
    # Die Vorgängerin behält ihre Haken, Kommentare und Tickets.
    assert [item.done for item in w.tasks.checklist(task_id)] == [True, False, False]
    assert len(w.tasks.comments(task_id)) == 2
    assert w.tasks.comments(successor.id) == []
    with w.database.connect() as conn:
        assert conn.execute("SELECT task_id FROM ticket_orders").fetchall()[0][0] == task_id
    # Verlauf: an der Folgeaufgabe nur „Angelegt“, an der Vorgängerin „Folgeaufgabe angelegt“.
    events = w.tasks.events(successor.id)
    assert [(e.field, e.title, e.new_value) for e in events] == [
        ("created", "Angelegt", f"folgt auf #{task_id}")
    ]
    newest = w.tasks.events(task_id)[0]
    assert (newest.title, newest.actor) == ("Folgeaufgabe angelegt", "anna")
    assert newest.new_value == f"#{successor.id}, fällig {successor.due_on:%d.%m.%Y}"
    # Verweise: Die Folgeaufgabe bekommt ihre eigenen Zeilen, ohne die aus dem Kommentar.
    assert {task.id for task in w.tasks.referring([("systems", 3)])} == {task_id, successor.id}
    assert [task.id for task in w.tasks.referring([("systems", 9)])] == [task_id]
    with w.database.connect() as conn:
        links = conn.execute(
            "SELECT kind, target_id FROM task_links WHERE task_id = ? ORDER BY kind",
            (successor.id,),
        ).fetchall()
    assert [tuple(row) for row in links] == [("systems", 3), ("tasks", 1)]
    page = client.get(f"/tasks/{successor.id}").text
    assert "#4711" not in page
    assert "Ticket 4711" not in page


# --- Rechte -------------------------------------------------------------------------------------


def test_viewer_completes_own_recurring_task_but_not_a_foreign_one(world) -> None:
    client, w = world
    own = recurring(w, "Meine", assignee_id=w.ids["bert"])
    foreign = recurring(w, "Fremd", assignee_id=w.ids["anna"])
    token = as_user(client, "bert")
    answer = set_status(client, token, own, "erledigt", "/tasks/")
    assert answer.status_code == 303
    assert "msg=recurred" in answer.headers["location"]
    (successor,) = successors(w, own)
    assert (successor.assignee_id, successor.team, successor.created_by) == (
        w.ids["bert"],
        "Betrieb",
        "bert",
    )
    # Die Folgeaufgabe ist wieder seine: Er sieht sie in „Meine Aufgaben“ und kann sie erledigen.
    assert f'href="/tasks/{successor.id}"' in client.get("/tasks/").text
    assert set_status(client, token, successor.id, "erledigt").status_code == 303
    assert len(successors(w, successor.id)) == 1
    assert set_status(client, token, foreign, "erledigt").status_code == 403
    assert successors(w, foreign) == []
    foreign_task = w.tasks.get(foreign)
    assert foreign_task is not None
    assert not foreign_task.is_done
    # „Wiederholung beenden“ und das Feld bleiben der Rolle „Benutzer“.
    page = client.get(f"/tasks/{foreign}").text
    assert "Wiederholung beenden" not in page
    assert "wöchentlich" in page
    answer = client.post(f"/tasks/{foreign}/recurrence/stop", data={"csrf_token": token})
    assert answer.status_code == 403
    assert w.tasks.get(foreign).recurrence == RECUR_WEEKLY  # type: ignore[union-attr]


def test_team_restriction_applies_to_completing_and_to_the_links(world) -> None:
    client, w = world
    betrieb = recurring(w, "Im Betrieb", assignee_id=w.ids["anna"])
    netz = recurring(w, "Im Netz", team="Netz", assignee_id=w.ids["carla"])
    token = as_user(client, "carla")
    # Fremdes Sachgebiet: wie nicht vorhanden, keine Folgeaufgabe.
    assert set_status(client, token, betrieb, "erledigt").status_code == 404
    assert successors(w, betrieb) == []
    answer = client.post(f"/tasks/{betrieb}/recurrence/stop", data={"csrf_token": token})
    assert answer.status_code == 404
    # Eigenes Sachgebiet: Folgeaufgabe im selben Sachgebiet.
    assert "msg=recurred" in set_status(client, token, netz, "erledigt").headers["location"]
    (successor,) = successors(w, netz)
    assert successor.team == "Netz"
    with teamscope.restricted(["Betrieb"]):
        assert w.tasks.get(successor.id) is None
        assert w.tasks.successor(netz) is None
    # Wechselt die Folgeaufgabe das Sachgebiet, sieht carla an der Vorgängerin keinen Namen mehr.
    with w.database.transaction() as conn:
        conn.execute(
            "UPDATE tasks SET team = 'Betrieb', title = 'Geheimer Titel' WHERE id = ?",
            (successor.id,),
        )
    page = client.get(f"/tasks/{netz}").text
    assert "Geheimer Titel" not in page
    assert "nicht mehr vorhanden oder für dich nicht sichtbar" in page
    # Und umgekehrt: Wer die Vorgängerin nicht sieht, bekommt kein „Folgt auf“.
    with w.database.transaction() as conn:
        conn.execute(
            "UPDATE tasks SET team = 'Netz', title = 'Folge' WHERE id = ?", (successor.id,)
        )
        conn.execute(
            "UPDATE tasks SET team = 'Betrieb', title = 'Geheime Vorgängerin' WHERE id = ?",
            (netz,),
        )
    page = client.get(f"/tasks/{successor.id}").text
    assert "Folgt auf" not in page
    assert "Geheime Vorgängerin" not in page


# --- Oberfläche ---------------------------------------------------------------------------------


def test_recurrence_shows_on_detail_card_and_list_with_icon_and_text(world) -> None:
    client, w = world
    task_id = recurring(w, assignee_id=w.ids["anna"])
    add_task(w, "Einmalig", assignee_id=w.ids["anna"], due_on=today(w))
    token = as_user(client, "anna")
    mark = re.compile(r'<span class="recurs"[^>]*><svg class="app-icon"[^>]*>.*?</svg>wöchentlich')
    for path in ("/tasks/", "/tasks/board?team=Betrieb", "/tasks/board?team=Betrieb&view=kanban"):
        page = client.get(path).text
        assert len(mark.findall(page)) == 1, path
        assert "repeat" not in page  # Symbol als SVG, nicht als Name
    detail = client.get(f"/tasks/{task_id}").text
    assert "<dt>Wiederholung</dt>" in detail
    assert mark.search(detail)
    assert "Beim Erledigen entsteht die Folgeaufgabe mit der nächsten Fälligkeit." in detail
    assert "Wiederholung beenden</button>" in detail
    assert "<dt>Wiederholung</dt>" not in client.get(f"/tasks/{task_id + 1}").text
    # Nach dem Erledigen: Hinweis mit Link in beide Richtungen, Eintrag im Verlauf.
    set_status(client, token, task_id, "erledigt")
    (successor,) = successors(w, task_id)
    old = client.get(f"/tasks/{task_id}").text
    assert re.search(
        rf'Folgeaufgabe: <a href="/tasks/{successor.id}">Sicherung prüfen</a>'
        rf' <span class="task-no">.*?#{successor.id}</span></span>'
        rf" \(fällig {successor.due_on:%d\.%m\.%Y}\)",
        old,
    )
    assert "Erneutes Erledigen legt keine weitere an." in old
    assert "Folgeaufgabe angelegt</td>" in old
    assert "Wiederholung beenden</button>" not in old
    new = client.get(f"/tasks/{successor.id}").text
    assert re.search(rf'Folgt auf <a href="/tasks/{task_id}">Sicherung prüfen</a>', new)
    assert "Wiederholung beenden</button>" in new
    # Im Board trägt nur noch die Folgeaufgabe das Zeichen.
    board = client.get("/tasks/board?team=Betrieb&view=kanban").text
    assert len(mark.findall(board)) == 1


def test_stop_recurrence_keeps_the_task_and_ends_the_series(world) -> None:
    client, w = world
    task_id = recurring(w)
    token = as_user(client, "anna")
    answer = client.post(
        f"/tasks/{task_id}/recurrence/stop", data={"csrf_token": token}, follow_redirects=False
    )
    assert answer.headers["location"] == f"/tasks/{task_id}?tab=angaben&msg=recurrence_stopped"
    assert "Die Wiederholung ist beendet." in client.get(answer.headers["location"]).text
    task = w.tasks.get(task_id)
    assert task is not None
    assert (task.recurrence, task.status, task.due_on) == ("", "offen", today(w))
    assert ("Aufgabe: Wiederholung beenden", f"#{task_id}") in audit(w)
    event = w.tasks.events(task_id)[0]
    assert (event.title, event.old_value, event.new_value) == (
        "Wiederholung",
        "wöchentlich",
        "keine",
    )
    assert "msg=status" in set_status(client, token, task_id, "erledigt").headers["location"]
    assert len(all_tasks(w)) == 1
    # Über das Formular geht dasselbe: „keine“ wählen.
    other = recurring(w, "Andere")
    data = task_form(token, title="Andere", recurrence="", due_on=day(today(w)))
    client.post(f"/tasks/{other}/edit", data=data, follow_redirects=False)
    assert w.tasks.get(other).recurrence == ""  # type: ignore[union-attr]


def test_deleting_one_task_of_a_series_keeps_the_others(world) -> None:
    client, w = world
    first = recurring(w)
    token = as_user(client, "anna")
    set_status(client, token, first, "erledigt")
    (second,) = successors(w, first)
    set_status(client, token, second.id, "erledigt")
    (third,) = successors(w, second.id)
    client.post(f"/tasks/{second.id}/delete", data={"csrf_token": token})
    assert [task.id for task in all_tasks(w)] == [first, third.id]
    left = w.tasks.get(third.id)
    assert left is not None
    assert left.follows_id is None
    assert left.recurs
    assert "Folgt auf" not in client.get(f"/tasks/{third.id}").text
    assert "nicht mehr vorhanden" in client.get(f"/tasks/{first}").text


# --- Benachrichtigung ---------------------------------------------------------------------------


class Sent:
    def __init__(self) -> None:
        self.calls: list[tuple[int, Message]] = []

    def __call__(self, user_id: int, message: Message) -> bool:
        self.calls.append((user_id, message))
        return True


@pytest.fixture
def portal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[TestClient, World, Sent]]:
    sent = Sent()
    monkeypatch.setattr(web_apps, "task_sender", lambda *_: sent)
    settings = load_settings(base_env(tmp_path))
    with make_client(settings) as client:
        w = build_world(settings)
        for name in ("anna", "bert"):
            give_receiver(w, name)
        yield client, w, sent


def new_assigned(w: World, sent: Sent, user: str, since: datetime) -> list[str]:
    notifier = TaskNotifier(
        w.database,
        w.tasks,
        send=sent,
        targets=lambda: set(w.ids.values()),
        zone=BERLIN,
        base_url="https://portal.example.test",
    )
    person = next(p for p in w.tasks.people("tasks") if p.id == w.ids[user])
    message = notifier.daily_message(person, utc_now() + timedelta(minutes=1), since)
    return [
        line.text
        for section in message.sections
        if section.title == "Neu zugewiesen"
        for line in section.lines
    ]


def test_successor_sends_no_immediate_message_and_follows_the_digest_rules(portal) -> None:
    client, w, sent = portal
    since = utc_now() - timedelta(hours=1)
    earlier = since - timedelta(hours=1)
    by_other, by_self = (
        w.tasks.create(
            TaskInput(
                title=title,
                team="Betrieb",
                assignee_id=w.ids["bert"],
                due_on=today(w),
                recurrence=RECUR_WEEKLY,
            ),
            actor="admin",
            now=earlier,
            actor_id=w.ids["admin"],
        )
        for title in ("Von anna erledigt", "Selbst erledigt")
    )
    # Vor der letzten Übersicht zugewiesen: zählt nicht als neu.
    assert new_assigned(w, sent, "bert", since) == []
    token = as_user(client, "anna")
    assert "msg=recurred" in set_status(client, token, by_other, "erledigt").headers["location"]
    data = task_form(
        token,
        title="Über das Formular",
        assignee=str(w.ids["bert"]),
        status="erledigt",
        recurrence=RECUR_DAILY,
        due_on=day(today(w)),
    )
    client.post("/tasks/new", data=data, follow_redirects=False)
    token = as_user(client, "bert")
    assert "msg=recurred" in set_status(client, token, by_self, "erledigt").headers["location"]
    # Keine Sofortnachricht für eine automatisch angelegte Folgeaufgabe; die eine hier gilt der
    # von anna angelegten Aufgabe selbst.
    assert [message.title for _, message in sent.calls] == ["Aufgabe zugewiesen: Über das Formular"]
    # Tagesübersicht: neu zugewiesen nur, was jemand anderes erledigt (und damit angelegt) hat.
    (other,) = successors(w, by_other)
    (own,) = successors(w, by_self)
    assert (other.assigned_by_id, own.assigned_by_id) == (w.ids["anna"], w.ids["bert"])
    lines = sorted(new_assigned(w, sent, "bert", since))
    assert lines == [
        f"Von anna erledigt (Betrieb), von anna, fällig am {other.due_on:%d.%m.%Y}",
        f"Über das Formular (Betrieb), von anna, fällig am {today(w) + timedelta(days=1):%d.%m.%Y}",
    ]
