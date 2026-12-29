"""Seit 3.72.0: weitere Takte der Wiederholung.

Alle zwei Wochen, werktags (Samstag und Sonntag übersprungen, Feiertage nicht) und jährlich.
Migration 111 erweitert dafür die Bedingung an ``tasks.recurrence`` und
``task_templates.recurrence``.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal import db
from infraportal.config import load_settings
from infraportal.db import _MIGRATIONS, Database, utc_now
from infraportal.tasks import planning
from infraportal.tasks.models import TaskInput
from infraportal.tasks.recurrence import (
    RECUR_BIWEEKLY,
    RECUR_DAILY,
    RECUR_MONTHLY,
    RECUR_WEEKDAYS,
    RECUR_WEEKLY,
    RECUR_YEARLY,
    RECURRENCE_TITLES,
    next_due,
)
from infraportal.tasks.repository import TaskRepository

from ..conftest import base_env, make_client
from .helpers import World, add_task, as_user, build_world, day, task_form

STAMP = "2026-12-01T00:00:00Z"


@pytest.fixture
def world(tmp_path: Path) -> Iterator[tuple[TestClient, World]]:
    settings = load_settings(base_env(tmp_path))
    with make_client(settings) as client:
        yield client, build_world(settings)


def today(world: World) -> date:
    return utc_now().astimezone(world.settings.display_timezone).date()


def next_weekday(after: date) -> date:
    """Unabhängig von ``next_due`` gerechnet: der nächste Tag nach ``after``, der Montag bis
    Freitag ist."""
    found = after + timedelta(days=1)
    while found.isoweekday() > 5:
        found += timedelta(days=1)
    return found


# --- Auswahl ------------------------------------------------------------------------------------


def test_titles_and_order_of_the_selection() -> None:
    assert list(RECURRENCE_TITLES.items()) == [
        ("", "keine"),
        (RECUR_DAILY, "täglich"),
        (RECUR_WEEKDAYS, "werktags (Mo bis Fr)"),
        (RECUR_WEEKLY, "wöchentlich"),
        (RECUR_BIWEEKLY, "alle zwei Wochen"),
        (RECUR_MONTHLY, "monatlich"),
        ("wochentag", "monatlich an einem Wochentag"),
        ("patchday", "monatlich nach dem Patchday"),
        ("vierteljaehrlich", "vierteljährlich"),
        ("halbjaehrlich", "halbjährlich"),
        (RECUR_YEARLY, "jährlich"),
    ]
    assert (RECUR_WEEKDAYS, RECUR_BIWEEKLY, RECUR_YEARLY) == (
        "werktags",
        "zweiwoechentlich",
        "jaehrlich",
    )


# --- Rechnung mit dem Datum: alle zwei Wochen ---------------------------------------------------


def test_biweekly_adds_fourteen_days_across_month_and_year() -> None:
    # Pünktlich erledigt, innerhalb des Monats.
    assert next_due(date(2026, 12, 7), RECUR_BIWEEKLY, date(2026, 12, 7)) == date(2026, 12, 21)
    # Vorab erledigt: Der Takt hängt an der Fälligkeit.
    assert next_due(date(2026, 12, 10), RECUR_BIWEEKLY, date(2026, 12, 7)) == date(2026, 12, 24)
    # Über den Monatswechsel (November hat 30 Tage, Februar 28 oder 29).
    assert next_due(date(2026, 11, 23), RECUR_BIWEEKLY, date(2026, 11, 23)) == date(2026, 12, 7)
    assert next_due(date(2027, 2, 22), RECUR_BIWEEKLY, date(2027, 2, 22)) == date(2027, 3, 8)
    assert next_due(date(2028, 2, 21), RECUR_BIWEEKLY, date(2028, 2, 21)) == date(2028, 3, 6)
    # Über den Jahreswechsel.
    assert next_due(date(2026, 12, 21), RECUR_BIWEEKLY, date(2026, 12, 21)) == date(2027, 1, 4)
    assert next_due(date(2026, 12, 31), RECUR_BIWEEKLY, date(2026, 12, 31)) == date(2027, 1, 14)


def test_biweekly_keeps_the_weekday_across_the_clock_change() -> None:
    """Gerechnet wird mit Kalendertagen, nicht mit Stunden: Die Zeitumstellung (in Mitteleuropa
    am 28.03.2027 und am 31.10.2027) verschiebt nichts."""
    spring = next_due(date(2027, 3, 22), RECUR_BIWEEKLY, date(2027, 3, 22))
    autumn = next_due(date(2027, 10, 25), RECUR_BIWEEKLY, date(2027, 10, 25))
    assert (spring, autumn) == (date(2027, 4, 5), date(2027, 11, 8))
    assert (spring.isoweekday(), autumn.isoweekday()) == (1, 1)
    # Fällig am Tag der Umstellung selbst.
    assert next_due(date(2027, 3, 28), RECUR_BIWEEKLY, date(2027, 3, 28)) == date(2027, 4, 11)
    assert next_due(date(2027, 10, 31), RECUR_BIWEEKLY, date(2027, 10, 31)) == date(2027, 11, 14)


def test_biweekly_overdue_stays_in_its_rhythm_and_lands_after_today() -> None:
    now = date(2026, 12, 9)
    # Zwei Tage zu spät: ein Schritt genügt.
    assert next_due(date(2026, 12, 7), RECUR_BIWEEKLY, now) == date(2026, 12, 21)
    # Genau 14 Tage zu spät: Das Ergebnis wäre heute, also einen Schritt weiter.
    assert next_due(date(2026, 11, 25), RECUR_BIWEEKLY, now) == date(2026, 12, 23)
    # Lange überfällig: im Takt weiter, derselbe Wochentag, höchstens 14 Tage voraus.
    for back in range(0, 70):
        due = now - timedelta(days=back)
        found = next_due(due, RECUR_BIWEEKLY, now)
        assert now < found <= now + timedelta(days=14), back
        assert (found - due).days % 14 == 0, back


# --- Rechnung mit dem Datum: werktags -----------------------------------------------------------


def test_weekdays_skip_saturday_and_sunday() -> None:
    monday = date(2026, 12, 7)
    # Montag bis Donnerstag: der nächste Tag.
    for offset in range(4):
        due = monday + timedelta(days=offset)
        assert next_due(due, RECUR_WEEKDAYS, due) == due + timedelta(days=1), offset
    # Freitag → Montag.
    friday = date(2026, 12, 11)
    assert next_due(friday, RECUR_WEEKDAYS, friday) == date(2026, 12, 14)
    assert next_due(friday, RECUR_WEEKDAYS, friday).isoweekday() == 1


def test_weekdays_started_on_a_weekend_continue_on_monday() -> None:
    saturday, sunday = date(2026, 12, 12), date(2026, 12, 13)
    assert next_due(saturday, RECUR_WEEKDAYS, saturday) == date(2026, 12, 14)
    assert next_due(sunday, RECUR_WEEKDAYS, sunday) == date(2026, 12, 14)
    # Am Freitag fällig, am Samstag oder Sonntag erledigt: Montag, nicht Dienstag.
    assert next_due(date(2026, 12, 11), RECUR_WEEKDAYS, saturday) == date(2026, 12, 14)
    assert next_due(date(2026, 12, 11), RECUR_WEEKDAYS, sunday) == date(2026, 12, 14)
    # Am Freitag fällig, am Montag danach erledigt: Dienstag (immer nach heute).
    assert next_due(date(2026, 12, 11), RECUR_WEEKDAYS, date(2026, 12, 14)) == date(2026, 12, 15)


def test_weekdays_ignore_public_holidays_and_cross_the_year() -> None:
    """Feiertage zählen nicht: Auch der 25.12. und der 01.01. sind
    Termine, wenn sie auf Montag bis Freitag fallen."""
    assert next_due(date(2026, 12, 24), RECUR_WEEKDAYS, date(2026, 12, 24)) == date(2026, 12, 25)
    assert next_due(date(2026, 12, 31), RECUR_WEEKDAYS, date(2026, 12, 31)) == date(2027, 1, 1)
    # Freitag, 31.12.2027 → Montag, 03.01.2028.
    assert next_due(date(2027, 12, 31), RECUR_WEEKDAYS, date(2027, 12, 31)) == date(2028, 1, 3)


def test_weekdays_overdue_and_early() -> None:
    now = date(2026, 12, 9)  # Mittwoch
    for back in range(0, 40):
        found = next_due(now - timedelta(days=back), RECUR_WEEKDAYS, now)
        assert found == date(2026, 12, 10), back
    # Vorab erledigt: der Werktag nach der Fälligkeit.
    assert next_due(date(2026, 12, 11), RECUR_WEEKDAYS, now) == date(2026, 12, 14)
    # Jedes Ergebnis ist ein Tag von Montag bis Freitag und liegt nach heute und der Fälligkeit.
    for offset in range(-10, 11):
        for done in range(0, 8):
            due = now + timedelta(days=offset)
            day_done = now + timedelta(days=done)
            found = next_due(due, RECUR_WEEKDAYS, day_done)
            assert found == next_weekday(max(due, day_done)), (offset, done)


# --- Rechnung mit dem Datum: jährlich -----------------------------------------------------------


def test_yearly_keeps_day_and_month() -> None:
    assert next_due(date(2026, 12, 7), RECUR_YEARLY, date(2026, 12, 7)) == date(2027, 12, 7)
    # Vorab erledigt: Der Takt hängt an der Fälligkeit.
    assert next_due(date(2027, 3, 1), RECUR_YEARLY, date(2026, 12, 7)) == date(2028, 3, 1)
    assert next_due(date(2026, 12, 31), RECUR_YEARLY, date(2026, 12, 31)) == date(2027, 12, 31)
    # Überfällig, aber noch im selben Jahr: ein Jahr nach der Fälligkeit.
    assert next_due(date(2026, 3, 1), RECUR_YEARLY, date(2026, 12, 7)) == date(2027, 3, 1)
    # Jahre überfällig: derselbe Tag im ersten Jahr, in dem er nach heute liegt.
    assert next_due(date(2020, 12, 24), RECUR_YEARLY, date(2026, 12, 7)) == date(2026, 12, 24)
    assert next_due(date(2020, 12, 7), RECUR_YEARLY, date(2026, 12, 7)) == date(2027, 12, 7)
    assert next_due(date(2020, 3, 1), RECUR_YEARLY, date(2026, 12, 7)) == date(2027, 3, 1)


def test_yearly_from_the_29th_of_february() -> None:
    leap = date(2028, 2, 29)
    # Ohne gemerkten Tag (wie die Vorschau der ersten Runde): der letzte Tag des Februars.
    assert next_due(leap, RECUR_YEARLY, leap) == date(2029, 2, 28)
    # Mit gemerktem Tag 29: in Nicht-Schaltjahren der 28.02., im nächsten Schaltjahr wieder der 29.
    current = leap
    seen = []
    for _ in range(5):
        current = next_due(current, RECUR_YEARLY, current, 29)
        seen.append(current)
    assert seen == [
        date(2029, 2, 28),
        date(2030, 2, 28),
        date(2031, 2, 28),
        date(2032, 2, 29),
        date(2033, 2, 28),
    ]
    # Ohne gemerkten Tag bliebe es beim 28.
    assert next_due(date(2031, 2, 28), RECUR_YEARLY, date(2031, 2, 28)) == date(2032, 2, 28)
    # 2100 ist kein Schaltjahr.
    assert next_due(date(2096, 2, 29), RECUR_YEARLY, date(2099, 3, 1), 29) == date(2100, 2, 28)
    # Jahre überfällig vom 29.02. aus.
    assert next_due(date(2024, 2, 29), RECUR_YEARLY, date(2026, 12, 7), 29) == date(2027, 2, 28)
    assert next_due(date(2024, 2, 29), RECUR_YEARLY, date(2028, 2, 28), 29) == date(2028, 2, 29)
    assert next_due(date(2024, 2, 29), RECUR_YEARLY, date(2028, 2, 29), 29) == date(2029, 2, 28)


def test_every_rhythm_lands_after_today_and_unknown_ones_fail() -> None:
    now = date(2026, 12, 7)
    rules = {"wochentag": "wochentag:2:1", "patchday": "patchday:3"}
    for key in RECURRENCE_TITLES:
        if not key:
            continue
        recurrence = rules.get(key, key)
        for back in (0, 1, 6, 7, 13, 14, 15, 27, 28, 31, 365, 366, 800):
            assert next_due(now - timedelta(days=back), recurrence, now) > now, (recurrence, back)
    for unknown in ("", "stuendlich", "Jaehrlich"):
        with pytest.raises(ValueError, match="Unbekannte Wiederholung"):
            next_due(now, unknown, now)


# --- Über das Repository: Folgeaufgabe, gemerkter Tag, Vorschau ---------------------------------


def chain(w: World, first: int, days: list[date]) -> list[tuple[date | None, int | None]]:
    """Erledigt nacheinander am jeweiligen Tag und liefert Fälligkeit und gemerkten Tag der
    Folgeaufgaben."""
    now = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
    seen = []
    current = first
    for step in days:
        task = w.tasks.get(current)
        assert task is not None
        new = w.tasks.set_status(task, "erledigt", "", actor="anna", now=now, today=step)
        assert new is not None
        follow = w.tasks.get(new)
        assert follow is not None
        assert follow.recurrence == task.recurrence
        seen.append((follow.due_on, follow.recurrence_day))
        current = new
    return seen


def test_yearly_remembers_the_29th_through_the_repository(world) -> None:
    _, w = world
    first = add_task(w, "Jahresprüfung", due_on=date(2028, 2, 29), recurrence=RECUR_YEARLY)
    task = w.tasks.get(first)
    assert task is not None
    assert task.recurrence_day == 29
    steps = [date(2028, 2, 29), date(2029, 2, 28), date(2030, 2, 28), date(2031, 2, 28)]
    assert chain(w, first, steps) == [
        (date(2029, 2, 28), 29),
        (date(2030, 2, 28), 29),
        (date(2031, 2, 28), 29),
        (date(2032, 2, 29), 29),
    ]


def test_weekdays_and_biweekly_through_the_repository(world) -> None:
    _, w = world
    friday = date(2026, 12, 11)
    daily = add_task(w, "Postfach", due_on=friday, recurrence=RECUR_WEEKDAYS)
    assert chain(w, daily, [friday, date(2026, 12, 14), date(2026, 12, 19)]) == [
        (date(2026, 12, 14), None),
        (date(2026, 12, 15), None),
        (date(2026, 12, 21), None),
    ]
    sprint = add_task(w, "Rückblick", due_on=date(2026, 12, 21), recurrence=RECUR_BIWEEKLY)
    assert chain(w, sprint, [date(2026, 12, 21), date(2027, 1, 4)]) == [
        (date(2027, 1, 4), None),
        (date(2027, 1, 18), None),
    ]


def test_calendar_preview_follows_the_new_rhythms(world) -> None:
    _, w = world
    thursday = date(2026, 12, 10)
    win = planning.Window(start=date(2026, 12, 1), end=date(2028, 1, 1), today=date(2026, 12, 1))
    found = {}
    for recurrence in (RECUR_WEEKDAYS, RECUR_BIWEEKLY, RECUR_YEARLY):
        task = w.tasks.get(add_task(w, recurrence, due_on=thursday, recurrence=recurrence))
        assert task is not None
        found[recurrence] = planning.planned_dates(task, win)
    assert found[RECUR_WEEKDAYS][:3] == [date(2026, 12, 11), date(2026, 12, 14), date(2026, 12, 15)]
    assert all(d.isoweekday() <= 5 for d in found[RECUR_WEEKDAYS])
    assert found[RECUR_BIWEEKLY][:3] == [date(2026, 12, 24), date(2027, 1, 7), date(2027, 1, 21)]
    assert found[RECUR_YEARLY] == [date(2027, 12, 10)]


# --- Über die Oberfläche ------------------------------------------------------------------------


def set_status(client: TestClient, token: str, task_id: int, status: str):
    return client.post(
        f"/tasks/{task_id}/status",
        data={"csrf_token": token, "status": status, "waiting_for": "", "back": ""},
        follow_redirects=False,
    )


def test_form_offers_the_new_rhythms(world) -> None:
    client, _ = world
    as_user(client, "anna")
    form = client.get("/tasks/new").text
    options = [
        '<option value="" selected>keine</option>',
        '<option value="taeglich">täglich</option>',
        '<option value="werktags">werktags (Mo bis Fr)</option>',
        '<option value="woechentlich">wöchentlich</option>',
        '<option value="zweiwoechentlich">alle zwei Wochen</option>',
        '<option value="monatlich">monatlich</option>',
        '<option value="wochentag">monatlich an einem Wochentag</option>',
        '<option value="patchday">monatlich nach dem Patchday</option>',
        '<option value="vierteljaehrlich">vierteljährlich</option>',
        '<option value="halbjaehrlich">halbjährlich</option>',
        '<option value="jaehrlich">jährlich</option>',
    ]
    assert "".join(options) in form
    assert "„werktags“ überspringt Samstag und Sonntag, Feiertage nicht" in form


@pytest.mark.parametrize("recurrence", [RECUR_WEEKDAYS, RECUR_BIWEEKLY, RECUR_YEARLY])
def test_create_complete_and_get_the_successor_through_the_pages(world, recurrence: str) -> None:
    """Anlegen im Formular, Anzeige auf Detailseite und in „Meine Aufgaben“, Erledigen, Datum
    der Folgeaufgabe."""
    client, w = world
    token = as_user(client, "anna")
    due = today(w)
    title = RECURRENCE_TITLES[recurrence]
    data = task_form(token, title="Protokolle sichten", recurrence=recurrence, due_on=day(due))
    answer = client.post("/tasks/new", data=data, follow_redirects=False)
    assert answer.status_code == 303
    with w.database.connect() as conn:
        (task_id,) = [row[0] for row in conn.execute("SELECT id FROM tasks")]
    task = w.tasks.get(task_id)
    assert task is not None
    assert (task.recurrence, task.recurs, task.recurrence_title) == (recurrence, True, title)
    assert task.recurrence_day == (due.day if recurrence == RECUR_YEARLY else None)
    detail = client.get(f"/tasks/{task_id}").text
    assert f"</svg>{title}</span>" in detail
    assert "Beim Erledigen entsteht die Folgeaufgabe mit der nächsten Fälligkeit." in detail
    assert f'title="Wiederholung: {title}. Beim Erledigen' in client.get("/tasks/").text
    edit = client.get(f"/tasks/{task_id}/edit").text
    assert f'<option value="{recurrence}" selected>{title}</option>' in edit

    answer = set_status(client, token, task_id, "erledigt")
    assert answer.headers["location"] == f"/tasks/{task_id}?msg=recurred"
    (successor,) = [t for t in map(w.tasks.get, range(1, 5)) if t and t.follows_id == task_id]
    if recurrence == RECUR_WEEKDAYS:
        expected = next_weekday(due)
    elif recurrence == RECUR_BIWEEKLY:
        expected = due + timedelta(days=14)
    else:
        last = 28 if due.month == 2 and due.day == 29 else due.day
        expected = date(due.year + 1, due.month, last)
    assert (successor.due_on, successor.recurrence, successor.status) == (
        expected,
        recurrence,
        "offen",
    )
    old = client.get(f"/tasks/{task_id}").text
    assert f"(fällig {day(expected)})" in old
    with closing(sqlite3.connect(w.settings.database_path)) as conn:
        events = conn.execute(
            "SELECT new_value FROM task_events WHERE task_id = ? AND field = 'successor'",
            (task_id,),
        ).fetchall()
    assert events == [(f"#{successor.id}, fällig {day(expected)}",)]


def test_changing_the_rhythm_is_in_the_history_and_resets_the_day(world) -> None:
    client, w = world
    token = as_user(client, "anna")
    data = task_form(token, recurrence=RECUR_YEARLY, due_on="29.02.2028")
    client.post("/tasks/new", data=data, follow_redirects=False)
    with w.database.connect() as conn:
        (task_id,) = [row[0] for row in conn.execute("SELECT id FROM tasks")]
    assert w.tasks.get(task_id).recurrence_day == 29  # type: ignore[union-attr]
    data = task_form(token, recurrence=RECUR_BIWEEKLY, due_on="29.02.2028")
    client.post(f"/tasks/{task_id}/edit", data=data, follow_redirects=False)
    task = w.tasks.get(task_id)
    assert task is not None
    assert (task.recurrence, task.recurrence_day) == (RECUR_BIWEEKLY, None)
    event = next(e for e in w.tasks.events(task_id) if e.field == "recurrence")
    assert (event.old_value, event.new_value) == ("jährlich", "alle zwei Wochen")
    # Ein unbekannter Wert aus dem Formular gilt weiter als „keine“.
    data = task_form(token, title="Unbekannt", recurrence="stuendlich", due_on="01.03.2028")
    client.post("/tasks/new", data=data, follow_redirects=False)
    with w.database.connect() as conn:
        rows = conn.execute("SELECT recurrence FROM tasks WHERE title = 'Unbekannt'").fetchall()
    assert [row[0] for row in rows] == [""]


def test_task_preset_takes_the_new_rhythms(world) -> None:
    client, w = world
    token = as_user(client, "anna")
    form = client.get("/tasks/templates/tasks/new").text
    for key in (RECUR_WEEKDAYS, RECUR_BIWEEKLY, RECUR_YEARLY):
        assert f'<option value="{key}"' in form
    data = {
        "csrf_token": token,
        "team": "Betrieb",
        "name": "Jahresprüfung",
        "title": "Zertifikate prüfen",
        "description": "",
        "priority": "normal",
        "tenants": "",
        "recurrence": RECUR_YEARLY,
        "due_days": "7",
        "checklist": "",
    }
    answer = client.post("/tasks/templates/tasks/new", data=data, follow_redirects=False)
    assert answer.status_code == 303, answer.text
    with w.database.connect() as conn:
        rows = conn.execute("SELECT name, recurrence FROM task_templates").fetchall()
    assert [tuple(row) for row in rows] == [("Jahresprüfung", RECUR_YEARLY)]
    assert '<td data-label="Wiederholung">jährlich</td>' in client.get("/tasks/templates").text


# --- Migration 111 ------------------------------------------------------------------------------


def _schema_110(path: Path) -> None:
    """Stand 110 mit Daten: zwei Benutzer, drei Aufgaben (eine gelöscht), Kindzeilen, Vorlage."""
    with pytest.MonkeyPatch.context() as patch:
        # Der echte Weg bis 110, mit den Python-Schritten 95 (AUTOINCREMENT) und 100.
        patch.setattr(db, "_MIGRATIONS", _MIGRATIONS[:110])
        Database(path).migrate()
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("PRAGMA foreign_keys = ON")
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 110
        conn.execute(
            "INSERT INTO users (username, password_hash, role, created_at)"
            " VALUES ('anna', 'x', 'user', ?)",
            (STAMP,),
        )
        conn.execute(
            "INSERT INTO tasks (title, description, team, assignee_id, status, due_on, priority,"
            " tenants, created_by, created_at, updated_at, done_at, assigned_at, assigned_by_id,"
            " recurrence, recurrence_day, recurred_at, progress, start_on, blocked_reason,"
            " blocked_ticket)"
            " VALUES ('Alt', 'Text', 'Betrieb', 1, 'erledigt', '2026-11-30', 'hoch', 'Mandant A',"
            " 'anna', ?, ?, ?, ?, 1, 'monatlich', 30, ?, 50, '2026-11-01', 'wartet', 7)",
            (STAMP, STAMP, STAMP, STAMP, STAMP),
        )
        conn.execute(
            "INSERT INTO tasks (title, team, due_on, created_at, updated_at, recurrence,"
            " recurrence_day, follows_id)"
            " VALUES ('Folge', 'Betrieb', '2026-12-30', ?, ?, 'monatlich', 30, 1)",
            (STAMP, STAMP),
        )
        conn.execute(
            "INSERT INTO tasks (title, team, created_at, updated_at) VALUES ('Weg', 'Netz', ?, ?)",
            (STAMP, STAMP),
        )
        conn.execute("DELETE FROM tasks WHERE id = 3")
        conn.execute(
            "INSERT INTO task_checklist (task_id, position, text, done) VALUES (2, 1, 'P', 1)"
        )
        conn.execute(
            "INSERT INTO task_comments (task_id, author_name, text, created_at)"
            " VALUES (2, 'anna', 'Kommentar', ?)",
            (STAMP,),
        )
        conn.execute(
            "INSERT INTO task_events (task_id, at, actor, field, old_value, new_value)"
            " VALUES (1, ?, 'anna', 'status', 'Offen', 'Erledigt')",
            (STAMP,),
        )
        conn.execute("INSERT INTO task_links (task_id, kind, target_id) VALUES (1, 'systems', 3)")
        conn.execute("INSERT INTO task_blockers (task_id, blocker_id) VALUES (2, 1)")
        conn.execute(
            "INSERT INTO task_templates (team, name, title, recurrence, due_days, created_at,"
            " updated_at) VALUES ('Betrieb', 'Woche', 'Bericht', 'woechentlich', 7, ?, ?)",
            (STAMP, STAMP),
        )


def _dump(path: Path, table: str) -> list[tuple]:
    with closing(sqlite3.connect(path)) as conn:
        return conn.execute(f"SELECT * FROM {table} ORDER BY 1, 2").fetchall()  # noqa: S608


def _schema(path: Path, kind: str) -> list[tuple[str, str, str]]:
    with closing(sqlite3.connect(path)) as conn:
        return sorted(
            conn.execute(
                "SELECT name, tbl_name, sql FROM sqlite_master WHERE type = ?"
                " AND sql IS NOT NULL AND tbl_name NOT IN ('tasks', 'task_templates')",
                (kind,),
            )
        )


KEPT = (
    "tasks",
    "task_templates",
    "task_checklist",
    "task_comments",
    "task_events",
    "task_links",
    "task_blockers",
    "users",
)


def test_migration_111_widens_the_check_and_keeps_every_row(tmp_path: Path) -> None:
    path = tmp_path / "portal.sqlite3"
    _schema_110(path)
    before = {table: _dump(path, table) for table in KEPT}
    assert len(before["tasks"]) == 2
    tables, triggers = _schema(path, "table"), _schema(path, "trigger")
    with closing(sqlite3.connect(path)) as conn:
        indexes = sorted(
            conn.execute("SELECT name, tbl_name, sql FROM sqlite_master WHERE type = 'index'")
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE tasks SET recurrence = 'jaehrlich' WHERE id = 2")

    database = Database(path)
    with pytest.MonkeyPatch.context() as patch:
        # Genau bis 111: Spätere Migrationen legen eigene Tabellen an (112: Laufzeiten), und der
        # Vergleich des Schemas unten gälte sonst nicht mehr.
        patch.setattr(db, "_MIGRATIONS", _MIGRATIONS[:111])
        database.migrate()
    assert database.schema_version() == 111
    # Jede Zeile wie vorher, Spalte für Spalte, auch die Kindzeilen (DROP TABLE ohne Kaskade).
    assert {table: _dump(path, table) for table in KEPT} == before
    assert (_schema(path, "table"), _schema(path, "trigger")) == (tables, triggers)
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        assert indexes == sorted(
            conn.execute("SELECT name, tbl_name, sql FROM sqlite_master WHERE type = 'index'")
        )
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()
        assert not conn.execute(
            "SELECT name FROM sqlite_master WHERE name LIKE '%_umbau'"
        ).fetchall()
        for table in ("tasks", "task_templates"):
            sql = conn.execute("SELECT sql FROM sqlite_master WHERE name = ?", (table,)).fetchone()[
                0
            ]
            assert sql.count("CHECK (recurrence IN (") == 1, table
            assert (
                "CHECK (recurrence IN ('', 'taeglich', 'werktags', 'woechentlich',"
                " 'zweiwoechentlich', 'monatlich', 'jaehrlich'))" in sql
            ), table
            for value in ("werktags", "zweiwoechentlich", "jaehrlich", "taeglich", ""):
                conn.execute(f"UPDATE {table} SET recurrence = ?", (value,))  # noqa: S608
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(f"UPDATE {table} SET recurrence = 'stuendlich'")  # noqa: S608
        conn.rollback()
        # Die anderen Bedingungen und die Fremdschlüssel der Tabelle gelten weiter.
        for broken in (
            "UPDATE tasks SET status = 'unbekannt' WHERE id = 2",
            "UPDATE tasks SET progress = 55 WHERE id = 2",
            "UPDATE tasks SET follows_id = 99 WHERE id = 2",
            "UPDATE tasks SET assignee_id = 99 WHERE id = 2",
            "UPDATE task_templates SET due_days = 4000",
            "INSERT INTO task_checklist (task_id, position, text, done) VALUES (99, 1, 'x', 0)",
        ):
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(broken)
        # Die gelöschte Nummer 3 kommt nicht wieder (AUTOINCREMENT seit Migration 95).
        cursor = conn.execute(
            "INSERT INTO tasks (title, team, created_at, updated_at) VALUES ('Neu', 'Netz', ?, ?)",
            (STAMP, STAMP),
        )
        assert cursor.lastrowid == 4
        # Aufgabe weg: Kindzeilen mit, die Folgeaufgabe bleibt ohne Verweis.
        conn.execute("DELETE FROM tasks WHERE id = 1")
        assert conn.execute("SELECT id, follows_id FROM tasks ORDER BY id").fetchall() == [
            (2, None),
            (4, None),
        ]
        assert conn.execute("SELECT COUNT(*) FROM task_events").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM task_blockers").fetchone()[0] == 0


def test_migration_111_runs_on_empty_tables_and_only_once(tmp_path: Path) -> None:
    path = tmp_path / "portal.sqlite3"
    database = Database(path)
    database.migrate()
    database.migrate()
    tasks = TaskRepository(database)
    first = tasks.create(
        TaskInput(title="A", team="Netz", due_on=date(2026, 12, 11), recurrence=RECUR_WEEKDAYS),
        actor="x",
        now=utc_now(),
    )
    assert first == 1
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 0  # neue Verbindung
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()


def test_migration_111_stops_when_the_check_is_not_the_known_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Steht die Bedingung nicht genau einmal in der Tabelle, bricht der Umbau ab und nichts
    ändert sich."""
    path = tmp_path / "portal.sqlite3"
    _schema_110(path)
    before = _dump(path, "tasks")
    monkeypatch.setattr(db, "_RECURRENCE_CHECK_OLD", "CHECK (recurrence IN (''))")
    with pytest.raises(RuntimeError, match="Tabelle tasks"):
        Database(path).migrate()
    assert Database(path).schema_version() == 110
    assert _dump(path, "tasks") == before


def test_migration_111_leaves_a_table_that_already_has_the_new_check(tmp_path: Path) -> None:
    """Läuft der Schritt noch einmal über den neuen Stand, baut er nichts um."""
    path = tmp_path / "portal.sqlite3"
    Database(path).migrate()
    with closing(sqlite3.connect(path)) as conn:
        before = conn.execute("SELECT name, rootpage FROM sqlite_master ORDER BY name").fetchall()
        db._widen_recurrence(conn)
        after = conn.execute("SELECT name, rootpage FROM sqlite_master ORDER BY name").fetchall()
    assert after == before
