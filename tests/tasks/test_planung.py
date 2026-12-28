"""Seit 3.51.0: Zeitstrahl, Jahreskalender, Auslastung und die Leitung eines Sachgebiets.

Die Rechnung (``tasks/planning.py``) läuft gegen ein festes „heute“; die Seiten gegen das
heutige Datum, deshalb stehen ihre Fälligkeiten relativ dazu.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import load_settings
from infraportal.db import utc_now
from infraportal.repository import ROLE_VIEWER
from infraportal.tasks import planning
from infraportal.tasks.models import STATUS_DONE, STATUS_WAITING, STATUS_WORKING, Task
from infraportal.tasks.recurrence import RECUR_MONTHLY
from infraportal.web.common import leader_post

from ..conftest import base_env, make_client
from .helpers import World, add_helper, add_task, as_user, build_world, day, task_form

TODAY = date(2026, 12, 9)
WIN = planning.window(TODAY)


@pytest.fixture
def world(tmp_path: Path) -> Iterator[tuple[TestClient, World]]:
    settings = load_settings(base_env(tmp_path))
    with make_client(settings) as client:
        yield client, build_world(settings)


def task_of(w: World, task_id: int) -> Task:
    task = w.tasks.get(task_id)
    assert task is not None
    return task


def move(w: World, task_id: int, status: str, waiting: str = "") -> None:
    w.tasks.set_status(task_of(w, task_id), status, waiting, actor="admin", now=utc_now())


# --- Rechnung -------------------------------------------------------------------------------


def test_window_runs_twelve_months_from_the_first() -> None:
    assert (WIN.start, WIN.end) == (date(2026, 12, 1), date(2027, 12, 1))
    assert WIN.months[0] == date(2026, 12, 1)
    assert WIN.months[-1] == date(2027, 11, 1)
    assert len(WIN.months) == 12
    assert WIN.position(date(2026, 11, 3)) == 0.0
    assert WIN.position(date(2027, 1, 1)) == pytest.approx(100 / 12, abs=0.01)
    assert WIN.position(date(2028, 1, 1)) == 100.0
    assert WIN.month_index(date(2027, 2, 14)) == 2
    assert WIN.month_index(date(2026, 11, 30)) is None
    assert planning.month_label(date(2027, 3, 1)) == "März 2027"
    assert planning.month_label(date(2027, 3, 1), short=True) == "Mär 27"


def test_bar_kinds_and_tones(world) -> None:
    _, w = world
    bar = add_task(w, "Balken", start_on=date(2026, 12, 10), due_on=date(2027, 1, 20))
    dot = add_task(w, "Punkt", due_on=date(2027, 3, 15))
    old = add_task(w, "Alt", due_on=date(2026, 10, 5))
    far = add_task(w, "Fern", due_on=date(2028, 2, 1))
    none = add_task(w, "Ohne Datum")
    waits = add_task(w, "Wartet", due_on=date(2027, 2, 1))
    move(w, waits, STATUS_WAITING, "Lieferant")
    late_waits = add_task(w, "Wartet überfällig", due_on=date(2026, 12, 2))
    move(w, late_waits, STATUS_WAITING, "Lieferant")
    running = add_task(w, "Läuft", start_on=date(2026, 12, 3))

    found = planning.bar_of(task_of(w, bar), WIN)
    assert found is not None
    assert (found.kind, found.tone, found.before, found.after) == (
        planning.KIND_BAR,
        planning.TONE_NORMAL,
        False,
        False,
    )
    assert 0 < found.left < found.left + found.width < 100

    found = planning.bar_of(task_of(w, dot), WIN)
    assert found is not None
    assert (found.kind, found.width) == (planning.KIND_DOT, 0.0)

    # Fälligkeit im vergangenen Monat: bleibt sichtbar, am linken Rand und rot.
    found = planning.bar_of(task_of(w, old), WIN)
    assert found is not None
    assert (found.kind, found.tone, found.before, found.left) == (
        planning.KIND_DOT,
        planning.TONE_LATE,
        True,
        0.0,
    )

    assert planning.bar_of(task_of(w, far), WIN) is None
    assert planning.bar_of(task_of(w, none), WIN) is None
    assert planning.tone_of(task_of(w, waits), TODAY) == planning.TONE_WAIT
    # Rot schlägt gelb.
    assert planning.tone_of(task_of(w, late_waits), TODAY) == planning.TONE_LATE

    found = planning.bar_of(task_of(w, running), WIN)
    assert found is not None
    assert found.kind == planning.KIND_OPEN
    assert found.left + found.width == pytest.approx(WIN.position(TODAY + timedelta(days=1)))


def test_bar_runs_out_on_the_right(world) -> None:
    _, w = world
    long = add_task(w, "Lang", start_on=date(2027, 6, 1), due_on=date(2028, 3, 1))
    found = planning.bar_of(task_of(w, long), WIN)
    assert found is not None
    assert found.after
    assert found.left + found.width == pytest.approx(100.0)


def test_timeline_groups_by_person_and_lists_the_rest(world) -> None:
    _, w = world
    add_task(w, "Anna 1", assignee_id=w.ids["anna"], due_on=date(2027, 1, 10))
    add_task(w, "Anna alt", assignee_id=w.ids["anna"], due_on=date(2026, 11, 2))
    add_task(w, "Niemand", due_on=date(2027, 1, 10))
    add_task(w, "Ohne Datum", assignee_id=w.ids["anna"])
    add_task(w, "Fern", assignee_id=w.ids["anna"], due_on=date(2028, 5, 1))
    done = add_task(w, "Fertig", assignee_id=w.ids["anna"], due_on=date(2027, 1, 11))
    move(w, done, STATUS_DONE)
    tasks = w.tasks.for_team("Betrieb", utc_now() - timedelta(days=30))
    found = planning.timeline(tasks, WIN, {w.ids["anna"]: "Anna"})
    assert [lane.label for lane in found.lanes] == ["Ohne Verantwortlichen", "Anna"]
    # Die überfällige Aufgabe von früher steht zuerst.
    assert [bar.task.title for bar in found.lanes[1].bars] == ["Anna alt", "Anna 1"]
    assert [task.title for task in found.undated] == ["Ohne Datum"]
    assert [task.title for task in found.later] == ["Fern"]
    assert 0 < found.today_position < 100 / 12


def test_year_counts_days_and_keeps_old_overdue(world) -> None:
    _, w = world
    add_task(w, "Offen", due_on=date(2027, 1, 10))
    add_task(w, "Auch offen", due_on=date(2027, 1, 10))
    add_task(w, "Überfällig", due_on=date(2026, 12, 2))
    add_task(w, "Vom Vormonat", due_on=date(2026, 11, 20))
    add_task(w, "Ohne Datum")
    done = add_task(w, "Fertig", due_on=date(2026, 12, 4))
    move(w, done, STATUS_DONE)
    add_task(w, "Monatlich", due_on=date(2026, 12, 15), recurrence=RECUR_MONTHLY)
    tasks = w.tasks.for_team("Betrieb", utc_now() - timedelta(days=30))
    found = planning.year(tasks, WIN)

    def cell(wanted: date) -> planning.Day:
        for month in found.months:
            for week in month.weeks:
                for entry in week:
                    if entry is not None and entry.day == wanted:
                        return entry
        raise AssertionError(wanted)

    assert len(found.months) == 12
    assert found.months[0].title == "Dezember 2026"
    assert found.months[0].key == "2026-12"
    assert cell(date(2027, 1, 10)).open == 2
    assert cell(date(2026, 12, 2)).late == 1
    assert cell(date(2026, 12, 4)).done == 1
    assert [task.title for task in found.before] == ["Vom Vormonat"]
    assert [task.title for task in found.undated] == ["Ohne Datum"]
    # Die wiederkehrende Aufgabe selbst am 15.12., die vorausberechneten Termine danach.
    assert cell(date(2026, 12, 15)).open == 1
    assert cell(date(2027, 1, 15)).planned == 1
    assert len(found.planned) == 11
    assert found.months[1].due == 2
    picked, planned = planning.chosen_tasks(tasks, found, month=date(2027, 1, 1))
    assert sorted(task.title for task in picked) == ["Auch offen", "Offen"]
    assert [entry.day for entry in planned] == [date(2027, 1, 15)]
    picked, planned = planning.chosen_tasks(tasks, found, day=date(2026, 12, 2))
    assert [task.title for task in picked] == ["Überfällig"]
    assert planned == []


def test_load_counts_tasks_per_person_and_month(world) -> None:
    _, w = world
    anna, carla = w.ids["anna"], w.ids["carla"]
    add_task(w, "Jan 1", assignee_id=anna, due_on=date(2027, 1, 10))
    add_task(w, "Jan 2", assignee_id=anna, due_on=date(2027, 1, 20))
    helped = add_task(w, "Jan 3", assignee_id=anna, due_on=date(2027, 1, 25))
    add_helper(w, helped, "dora")
    add_task(w, "Bald", assignee_id=anna, due_on=date(2026, 12, 12))
    add_task(w, "Überfällig", assignee_id=anna, due_on=date(2026, 12, 1))
    add_task(w, "Alt", assignee_id=anna, due_on=date(2026, 10, 1))
    add_task(w, "Ohne Datum", assignee_id=anna)
    add_task(w, "Fern", assignee_id=anna, due_on=date(2028, 1, 1))
    waits = add_task(w, "Wartet", assignee_id=anna, due_on=date(2027, 4, 1))
    move(w, waits, STATUS_WAITING, "Lieferant")
    done = add_task(w, "Fertig", assignee_id=anna, due_on=date(2027, 1, 12))
    move(w, done, STATUS_DONE)
    add_task(w, "Niemand", due_on=date(2027, 2, 1))
    tasks = w.tasks.for_team("Betrieb", utc_now() - timedelta(days=30))
    rows = planning.load(tasks, WIN, [(anna, "Anna"), (carla, "Carla"), (w.ids["dora"], "Dora")])
    assert [row.label for row in rows] == ["Anna", "Carla", "Dora", "Ohne Verantwortlichen"]
    first = rows[0]
    assert first.months[1].own == 3
    assert first.months[1].level == 2
    assert first.months[0].own == 2
    assert (first.before.own, first.undated.own, first.later.own) == (1, 1, 1)
    assert (first.open, first.overdue, first.soon, first.waiting) == (9, 2, 1, 1)
    assert first.total == 9
    # Wer niemandem zugewiesen ist, steht trotzdem in der Tabelle.
    assert (rows[1].open, rows[1].months[1].own) == (0, 0)
    assert (rows[2].helping, rows[2].months[1].helping, rows[2].open) == (1, 1, 0)
    assert rows[3].months[2].own == 1
    assert planning.Cell(own=0).level == 0
    assert planning.Cell(own=40).level == 5


# --- Beginn ---------------------------------------------------------------------------------


def test_begin_is_the_field_or_the_first_step_out_of_open(world) -> None:
    client, w = world
    token = as_user(client, "admin")
    today = date.today()
    answer = client.post(
        "/tasks/new",
        data=task_form(token, start_on=day(today), due_on=day(today + timedelta(days=20))),
        follow_redirects=False,
    )
    assert answer.status_code == 303
    task_id = int(answer.headers["location"].split("/")[-1].split("?")[0])
    assert task_of(w, task_id).start_on == today
    assert task_of(w, task_id).begin == today
    assert "Beginn" in client.get(f"/tasks/{task_id}").text

    answer = client.post(
        "/tasks/new",
        data=task_form(token, start_on=day(today + timedelta(days=5)), due_on=day(today)),
        follow_redirects=False,
    )
    assert answer.status_code == 400
    assert "Der Beginn liegt nach der Fälligkeit." in answer.text

    plain = add_task(w, "Ohne Beginn")
    assert task_of(w, plain).begin is None
    move(w, plain, STATUS_WORKING)
    started = task_of(w, plain).started_at
    assert started is not None
    assert task_of(w, plain).begin == started.date()
    # Der Zeitpunkt bleibt stehen, auch wenn die Aufgabe wieder wartet.
    move(w, plain, STATUS_WAITING, "Rückmeldung")
    assert task_of(w, plain).started_at == started


# --- Seiten ---------------------------------------------------------------------------------


def test_timeline_and_calendar_pages(world) -> None:
    client, w = world
    today = date.today()
    add_task(w, "Zertifikat tauschen", assignee_id=w.ids["anna"], due_on=today + timedelta(days=40))
    add_task(w, "Seit langem fällig", assignee_id=w.ids["anna"], due_on=today - timedelta(days=45))
    add_task(w, "Irgendwann", assignee_id=w.ids["anna"])
    add_task(w, "Fremd", team="Netz", due_on=today + timedelta(days=40))
    as_user(client, "anna")
    page = client.get("/tasks/timeline?team=Betrieb")
    assert page.status_code == 200
    assert "Zertifikat tauschen" in page.text
    assert "Seit langem fällig" in page.text
    assert "Irgendwann" in page.text
    assert "Fremd" not in page.text
    assert "/tasks/calendar?team=Betrieb" in page.text
    # „Auslastung“ nur für Admins und die Leitung.
    assert "/tasks/load" not in page.text
    assert "style=" not in page.text

    page = client.get("/tasks/calendar?team=Betrieb")
    assert page.status_code == 200
    assert "Seit langem fällig" in page.text
    assert page.text.count('class="cal-month') == 12
    assert "style=" not in page.text
    due = today + timedelta(days=40)
    if planning.window(today).contains(due):
        page = client.get(f"/tasks/calendar?team=Betrieb&day={due.isoformat()}")
        assert "Zertifikat tauschen" in page.text
    assert client.get("/tasks/calendar?team=Betrieb&day=quatsch&month=13").status_code == 200

    board = client.get("/tasks/board?team=Betrieb").text
    assert "/tasks/timeline?team=Betrieb" in board
    assert "/tasks/load" not in board


def test_restricted_user_sees_only_own_team_in_the_views(world) -> None:
    client, w = world
    add_task(w, "Netzaufgabe", team="Netz", due_on=date.today() + timedelta(days=3))
    add_task(w, "Betriebsaufgabe", due_on=date.today() + timedelta(days=3))
    as_user(client, "bert")
    for path in ("/tasks/timeline?team=Netz", "/tasks/calendar?team=Netz"):
        page = client.get(path)
        assert page.status_code == 200
        assert "Netzaufgabe" not in page.text, path


def test_load_is_for_admins_and_leaders_only(world) -> None:
    client, w = world
    add_task(w, "Zertifikat tauschen", assignee_id=w.ids["anna"], due_on=date.today())
    add_task(w, "Im Netz", team="Netz", assignee_id=w.ids["anna"], due_on=date.today())
    as_user(client, "anna")
    assert client.get("/tasks/load").status_code == 403
    assert client.get("/tasks/load?team=Betrieb").status_code == 403

    as_user(client, "admin")
    page = client.get("/tasks/load?team=Betrieb")
    assert page.status_code == 200
    assert "anna" in page.text
    assert "style=" not in page.text
    assert "/tasks/load?team=Betrieb" in client.get("/tasks/board?team=Betrieb").text

    w.users.set_teams("anna", ("Betrieb", "Netz"), restricted=False, leads=("Betrieb",))
    as_user(client, "anna")
    assert client.get("/tasks/load").status_code == 200
    assert client.get("/tasks/load?team=Betrieb").status_code == 200
    assert client.get("/tasks/load?team=Netz").status_code == 403
    assert "/tasks/load?team=Betrieb" in client.get("/tasks/timeline?team=Betrieb").text
    assert "/tasks/load" not in client.get("/tasks/timeline?team=Netz").text


# --- Leitung --------------------------------------------------------------------------------


def test_leading_needs_membership(world) -> None:
    _, w = world
    with pytest.raises(ValueError, match="Leitung"):
        w.users.set_teams("carla", ("Netz",), leads=("Betrieb",), restricted=True)
    w.users.set_teams("carla", ("Netz",), leads=("netz",), restricted=True)
    row = next(user for user in w.users.user_rows() if user.username == "carla")
    assert row.lead_teams == ("Netz",)
    # Ohne Angabe fällt die Leitung wieder weg.
    w.users.set_teams("carla", ("Netz",), restricted=True)
    row = next(user for user in w.users.user_rows() if user.username == "carla")
    assert row.lead_teams == ()


def test_admin_sets_the_lead_mark(world) -> None:
    client, w = world
    token = as_user(client, "admin")
    answer = client.post(
        "/admin/users/teams",
        data={
            "csrf_token": token,
            "username": "anna",
            "team-1": "Betrieb",
            "team-2": "Netz",
            "lead-2": "Netz",
        },
        follow_redirects=False,
    )
    assert answer.status_code == 303
    row = next(user for user in w.users.user_rows() if user.username == "anna")
    assert row.lead_teams == ("Netz",)
    page = client.get("/admin/users").text
    assert 'name="lead-' in page
    # Leitung ohne Zugehörigkeit lehnt das Portal ab.
    answer = client.post(
        "/admin/users/teams",
        data={"csrf_token": token, "username": "anna", "team-1": "Betrieb", "lead-2": "Netz"},
        follow_redirects=False,
    )
    row = next(user for user in w.users.user_rows() if user.username == "anna")
    assert row.lead_teams == ("Netz",)


def test_leader_post_lets_only_task_paths_through() -> None:
    assert leader_post("/tasks/new", ("Betrieb",))
    assert leader_post("/tasks/4/edit", ("Betrieb",))
    assert not leader_post("/tasks/new", ())
    assert not leader_post("/systems/systems/1/edit", ("Betrieb",))
    assert not leader_post("/tasksx/new", ("Betrieb",))


def test_read_only_leader_creates_assigns_and_edits_in_own_team(world) -> None:
    client, w = world
    assert next(u for u in w.users.user_rows() if u.username == "bert").role == ROLE_VIEWER
    w.users.set_teams("bert", ("Betrieb", "Netz"), restricted=False, leads=("Betrieb",))
    own = add_task(w, "Im Betrieb", assignee_id=w.ids["anna"])
    foreign = add_task(w, "Im Netz", team="Netz", assignee_id=w.ids["anna"])
    token = as_user(client, "bert")

    answer = client.post("/tasks/new", data=task_form(token, title="Neu"), follow_redirects=False)
    assert answer.status_code == 303
    answer = client.post(
        "/tasks/new", data=task_form(token, title="Fremd", team="Netz"), follow_redirects=False
    )
    assert answer.status_code == 400
    assert "Bitte ein Sachgebiet wählen, das du leitest." in answer.text

    answer = client.post(
        f"/tasks/{own}/assign",
        data={"csrf_token": token, "assignee": str(w.ids["bert"]), "back": "/tasks/"},
        follow_redirects=False,
    )
    assert answer.status_code == 303
    assert task_of(w, own).assignee_id == w.ids["bert"]
    answer = client.post(
        f"/tasks/{own}/edit",
        data=task_form(token, title="Umbenannt", assignee=str(w.ids["bert"])),
        follow_redirects=False,
    )
    assert answer.status_code == 303
    assert task_of(w, own).title == "Umbenannt"
    assert client.get(f"/tasks/{own}/edit").status_code == 200

    # Fremdes Sachgebiet: weder zuweisen noch bearbeiten.
    answer = client.post(
        f"/tasks/{foreign}/assign",
        data={"csrf_token": token, "assignee": str(w.ids["bert"]), "back": "/tasks/"},
        follow_redirects=False,
    )
    assert answer.status_code == 403
    assert client.get(f"/tasks/{foreign}/edit").status_code == 403
    assert task_of(w, foreign).assignee_id == w.ids["anna"]

    # Löschen bleibt der Rolle „Benutzer“ vorbehalten.
    answer = client.post(f"/tasks/{own}/delete", data={"csrf_token": token}, follow_redirects=False)
    assert answer.status_code == 403
    assert w.tasks.get(own) is not None


def test_read_only_without_lead_still_cannot_create(world) -> None:
    client, _ = world
    token = as_user(client, "bert")
    answer = client.post("/tasks/new", data=task_form(token), follow_redirects=False)
    assert answer.status_code == 403
    assert client.get("/tasks/new").status_code == 403
