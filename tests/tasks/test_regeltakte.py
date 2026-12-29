"""Takte mit eigener Regel (Wochentag im Monat, Patchday), vierteljährlich und halbjährlich."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal import db
from infraportal.config import load_settings
from infraportal.db import Database, utc_now
from infraportal.monthrules import nth_weekday, patchday
from infraportal.tasks import planning
from infraportal.tasks.models import TaskInput
from infraportal.tasks.recurrence import (
    first_due,
    next_due,
    recurrence_fields,
    recurrence_from,
    recurrence_title,
)
from infraportal.tasks.repository import TaskRepository

from ..conftest import base_env, make_client
from .helpers import World, add_task, as_user, build_world, day, task_form
from .test_takte import KEPT, _dump, _schema, _schema_110

SECOND_TUESDAY = "wochentag:2:1"
LAST_FRIDAY = "wochentag:5:4"


@pytest.fixture
def world(tmp_path: Path) -> Iterator[tuple[TestClient, World]]:
    settings = load_settings(base_env(tmp_path))
    with make_client(settings) as client:
        yield client, build_world(settings)


def today(world: World) -> date:
    return utc_now().astimezone(world.settings.display_timezone).date()


# --- Rechnung -----------------------------------------------------------------------------------


def test_quarterly_and_halfyearly_keep_the_day() -> None:
    due = date(2026, 11, 30)
    assert next_due(due, "vierteljaehrlich", due, 30) == date(2027, 2, 28)
    # Nach dem kurzen Februar wieder der 30.
    assert next_due(date(2027, 2, 28), "vierteljaehrlich", due, 30) == date(2027, 5, 30)
    assert next_due(date(2026, 8, 31), "halbjaehrlich", due, 31) == date(2027, 2, 28)
    # Lange überfällig: im selben Takt weiter, nach heute.
    assert next_due(date(2025, 1, 15), "vierteljaehrlich", due, 15) == date(2027, 1, 15)
    assert next_due(date(2025, 1, 15), "halbjaehrlich", date(2026, 7, 15), 15) == date(2027, 1, 15)
    # Vorab erledigt: Der Takt hängt an der Fälligkeit.
    assert next_due(date(2027, 3, 1), "vierteljaehrlich", due, 1) == date(2027, 6, 1)


def test_nth_weekday_follows_the_rule() -> None:
    assert next_due(date(2026, 12, 8), SECOND_TUESDAY, date(2026, 12, 8)) == date(2027, 1, 12)
    assert next_due(date(2026, 12, 25), LAST_FRIDAY, date(2026, 12, 25)) == date(2027, 1, 29)
    # Die Fälligkeit liegt nicht auf der Regel: der erste Termin danach.
    assert next_due(date(2026, 12, 1), LAST_FRIDAY, date(2026, 12, 1)) == date(2026, 12, 25)
    # Überfällig: nach heute.
    assert next_due(date(2026, 3, 10), SECOND_TUESDAY, date(2026, 12, 8)) == date(2027, 1, 12)
    with pytest.raises(ValueError, match="Unbekannte Wiederholung"):
        next_due(date(2026, 3, 10), "wochentag:6:1", date(2026, 12, 8))


def test_patchday_plus_days_may_end_in_the_next_month() -> None:
    late = "patchday:27"
    # Patchday 08.12.2026 + 27 Tage = 04.01.2027.
    assert next_due(date(2026, 12, 7), late, date(2026, 12, 7)) == date(2027, 1, 4)
    assert next_due(date(2027, 1, 4), late, date(2027, 1, 4)) == date(2027, 2, 8)
    assert first_due("patchday:0", date(2026, 12, 8)) == date(2026, 12, 8)
    assert first_due("patchday:0", date(2026, 12, 9)) == date(2027, 1, 12)


@pytest.mark.parametrize("rule", ["wochentag:1:0", SECOND_TUESDAY, LAST_FRIDAY, "patchday:3"])
def test_every_month_has_exactly_one_term(rule: str) -> None:
    current, found = date(2026, 1, 1), []
    while len(found) < 60:
        current = next_due(current, rule, current)
        found.append(current)
    assert len({(d.year, d.month) for d in found}) == 60
    kind, *parts = rule.split(":")
    for d in found:
        if kind == "patchday":
            assert d == patchday(d.year, d.month) + timedelta(days=int(parts[0]))
        else:
            assert d == nth_weekday(d.year, d.month, int(parts[0]), int(parts[1]))


def test_titles_and_form_values() -> None:
    assert recurrence_title(SECOND_TUESDAY) == "am zweiten Dienstag im Monat"
    assert recurrence_title(LAST_FRIDAY) == "am letzten Freitag im Monat"
    assert recurrence_title("patchday:0") == "am Patchday"
    assert recurrence_title("patchday:1") == "Patchday + 1 Tag"
    for value in ("", "monatlich", SECOND_TUESDAY, "patchday:27"):
        assert recurrence_from(recurrence_fields(value)) == value
    for nth, weekday in (("0", "1"), ("6", "1"), ("1", "7"), ("", ""), ("²", "1")):
        with pytest.raises(ValueError, match="Woche und Wochentag"):
            recurrence_from(
                {"recurrence": "wochentag", "recurrence_nth": nth, "recurrence_weekday": weekday}
            )
    for offset in ("28", "-1", "x", "1:2"):
        with pytest.raises(ValueError, match="0 bis 27"):
            recurrence_from({"recurrence": "patchday", "recurrence_offset": offset})


def test_calendar_preview_follows_the_rules(world) -> None:
    _, w = world
    win = planning.Window(start=date(2026, 12, 1), end=date(2027, 12, 1), today=date(2026, 12, 1))
    found = {}
    for rule in ("vierteljaehrlich", LAST_FRIDAY, "patchday:3"):
        task = w.tasks.get(add_task(w, rule, due_on=date(2026, 12, 11), recurrence=rule))
        assert task is not None
        found[rule] = planning.planned_dates(task, win)
    assert found["vierteljaehrlich"] == [date(2027, 3, 11), date(2027, 6, 11), date(2027, 9, 11)]
    assert found[LAST_FRIDAY][:2] == [date(2026, 12, 25), date(2027, 1, 29)]
    assert found["patchday:3"][:2] == [date(2027, 1, 15), date(2027, 2, 12)]


# --- Oberfläche ---------------------------------------------------------------------------------


def only_task(world: World):
    with world.database.connect() as conn:
        (task_id,) = [row[0] for row in conn.execute("SELECT MAX(id) FROM tasks")]
    task = world.tasks.get(task_id)
    assert task is not None
    return task


def test_form_stores_the_rule_and_fills_an_empty_due_date(world) -> None:
    client, w = world
    token = as_user(client, "anna")
    rule = {"recurrence": "patchday", "recurrence_offset": "3"}
    data = task_form(token, title="Updates", **rule)
    assert client.post("/tasks/new", data=data, follow_redirects=False).status_code == 303
    task = only_task(w)
    assert (task.recurrence, task.due_on) == ("patchday:3", first_due("patchday:3", today(w)))
    edit = client.get(f"/tasks/{task.id}/edit").text
    assert '<option value="patchday" selected>' in edit
    assert 'name="recurrence_offset" min="0" max="27" value="3"' in edit
    assert "</svg>Patchday + 3 Tage</span>" in client.get(f"/tasks/{task.id}").text

    # Nur die Regel ändert sich: im Verlauf mit altem und neuem Namen, die Fälligkeit bleibt.
    change = {"recurrence": "wochentag", "recurrence_nth": "2", "recurrence_weekday": "1"}
    data = task_form(token, title="Updates", due_on=day(task.due_on), **change)
    assert client.post(f"/tasks/{task.id}/edit", data=data, follow_redirects=False).is_redirect
    event = next(e for e in w.tasks.events(task.id) if e.field == "recurrence")
    assert (event.old_value, event.new_value) == (
        "Patchday + 3 Tage",
        "am zweiten Dienstag im Monat",
    )
    done = {"csrf_token": token, "status": "erledigt", "waiting_for": "", "back": ""}
    client.post(f"/tasks/{task.id}/status", data=done, follow_redirects=False)
    successor = w.tasks.successor(task.id)
    assert successor is not None
    assert successor.recurrence == SECOND_TUESDAY
    assert successor.due_on == next_due(task.due_on, SECOND_TUESDAY, today(w))


def test_form_rejects_a_broken_rule_and_still_wants_a_date(world) -> None:
    client, _ = world
    token = as_user(client, "anna")
    data = task_form(token, recurrence="patchday", recurrence_offset="40", due_on="")
    answer = client.post("/tasks/new", data=data)
    assert answer.status_code == 400
    assert "Bitte 0 bis 27 Tage nach dem Patchday angeben." in answer.text
    assert 'value="40"' in answer.text
    answer = client.post("/tasks/new", data=task_form(token, recurrence="vierteljaehrlich"))
    assert answer.status_code == 400
    assert "Eine wiederkehrende Aufgabe braucht eine Fälligkeit" in answer.text


def test_template_with_a_rule_needs_no_days(world) -> None:
    client, w = world
    token = as_user(client, "anna")
    data = {
        "csrf_token": token,
        "team": "Betrieb",
        "name": "Updates",
        "title": "Updates einspielen",
        "description": "",
        "priority": "normal",
        "tenants": "",
        "recurrence": "wochentag",
        "recurrence_nth": "5",
        "recurrence_weekday": "4",
        "recurrence_offset": "0",
        "due_days": "",
        "checklist": "",
    }
    answer = client.post("/tasks/templates/tasks/new", data=data, follow_redirects=False)
    assert answer.status_code == 303, answer.text
    page = client.get("/tasks/templates").text
    assert '<td data-label="Wiederholung">am letzten Freitag im Monat</td>' in page
    assert "nächster Termin der Wiederholung" in page
    form = client.get("/tasks/new?template=1").text
    assert '<option value="wochentag" selected>' in form
    assert f'value="{day(first_due(LAST_FRIDAY, today(w)))}"' in form
    assert '<option value="5" selected>am letzten</option>' in client.get(
        "/tasks/templates/tasks/1/edit"
    ).text  # fmt: skip
    # Vierteljährlich braucht die Tage weiter.
    data.update(name="Quartal", recurrence="vierteljaehrlich")
    assert client.post("/tasks/templates/tasks/new", data=data).status_code == 400


def test_template_from_a_task_leaves_the_date_to_the_rule(world) -> None:
    client, w = world
    task_id = add_task(w, "Updates", due_on=date(2030, 1, 8), recurrence="patchday:0")
    token = as_user(client, "anna")
    client.post(f"/tasks/{task_id}/template", data={"csrf_token": token, "name": "Updates"})
    with w.database.connect() as conn:
        row = conn.execute("SELECT recurrence, due_days FROM task_templates").fetchone()
    assert tuple(row) == ("patchday:0", None)


# --- Migration ----------------------------------------------------------------------------------


def test_migration_adds_the_rules_and_keeps_every_row(tmp_path: Path) -> None:
    path = tmp_path / "portal.sqlite3"
    _schema_110(path)
    before = {table: _dump(path, table) for table in KEPT}
    Database(path).migrate()
    after = {table: _dump(path, table) for table in KEPT}
    for table in KEPT:
        # users bekommt in späteren Migrationen weitere Spalten; die alten bleiben.
        assert [new[: len(old)] for old, new in zip(before[table], after[table], strict=True)] == (
            before[table]
        ), table
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()
        for table in ("tasks", "task_templates"):
            for value in (
                "vierteljaehrlich", "halbjaehrlich", "wochentag:5:6", "patchday:0", "patchday:27",
            ):  # fmt: skip
                conn.execute(f"UPDATE {table} SET recurrence = ?", (value,))  # noqa: S608
            for value in ("wochentag", "wochentag:6:0", "patchday:28", "patchday:3:1", "x"):
                with pytest.raises(sqlite3.IntegrityError):
                    conn.execute(f"UPDATE {table} SET recurrence = ?", (value,))  # noqa: S608
        conn.rollback()
        # Ein zweiter Lauf ändert nichts.
        schema = _schema(path, "table")
        roots = conn.execute("SELECT name, rootpage FROM sqlite_master ORDER BY name").fetchall()
        db._add_recurrence_rules(conn)
        assert (
            conn.execute("SELECT name, rootpage FROM sqlite_master ORDER BY name").fetchall()
            == roots
        )
        assert _schema(path, "table") == schema


def test_plain_monthly_tasks_are_unchanged(tmp_path: Path) -> None:
    database = Database(tmp_path / "portal.sqlite3")
    database.migrate()
    tasks = TaskRepository(database)
    due = date(2027, 1, 31)
    task_id = tasks.create(
        TaskInput(title="A", team="Netz", due_on=due, recurrence="monatlich"),
        actor="x",
        now=utc_now(),
    )
    task = tasks.get(task_id)
    assert task is not None
    tasks.set_status(task, "erledigt", "", actor="x", now=utc_now(), today=due)
    successor = tasks.successor(task_id)
    assert successor is not None
    assert (successor.due_on, successor.recurrence_day) == (date(2027, 2, 28), 31)
