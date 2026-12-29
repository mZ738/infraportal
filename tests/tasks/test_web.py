"""Seit 3.47.0: Anwendung Aufgaben, Stufe 1 - Seiten, Formulare, Board, Archiv, Hinweise."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import load_settings
from infraportal.db import to_db_timestamp, utc_now
from infraportal.tasks.web.lists import group_by_due

from ..conftest import base_env, make_client
from .helpers import World, add_task, as_user, build_world, day, give_receiver, task_form

PAGES = ("/tasks/", "/tasks/board", "/tasks/board?view=kanban", "/tasks/archive", "/tasks/new")


@pytest.fixture
def world(tmp_path: Path) -> Iterator[tuple[TestClient, World]]:
    settings = load_settings(base_env(tmp_path))
    with make_client(settings) as client:
        yield client, build_world(settings)


def audit(world: World) -> list[tuple[str, str]]:
    with closing(sqlite3.connect(world.settings.database_path)) as conn:
        return conn.execute(
            "SELECT action, target FROM audit_log WHERE action LIKE 'Aufgabe%' ORDER BY id"
        ).fetchall()


def test_pages_need_a_session(world) -> None:
    client, _ = world
    for path in PAGES:
        assert client.get(path, follow_redirects=False).status_code in (303, 307), path


def test_pages_render_empty_and_with_tasks(world) -> None:
    client, w = world
    as_user(client, "admin")
    for path in PAGES:
        assert client.get(path).status_code == 200, path
    add_task(w, "Leere Aufgabe", assignee_id=w.ids["admin"])
    for path in PAGES:
        assert client.get(path).status_code == 200, path
    assert "Leere Aufgabe" in client.get("/tasks/").text


def test_create_edit_and_history(world) -> None:
    client, w = world
    token = as_user(client, "anna")
    due = utc_now().date() + timedelta(days=3)
    answer = client.post(
        "/tasks/new",
        data=task_form(
            token,
            title="  Zertifikat   srv-app01 erneuern ",
            assignee=str(w.ids["carla"]),
            team="Netz",
            due_on=day(due),
            priority="hoch",
            tenants="Mandant A, mandant a, Mandant B",
            description="Erst prüfen,\ndann tauschen.",
        ),
        follow_redirects=False,
    )
    assert answer.status_code == 303
    task_id = int(answer.headers["location"].split("/")[-1].split("?")[0])
    task = w.tasks.get(task_id)
    assert task is not None
    assert task.title == "Zertifikat srv-app01 erneuern"
    assert task.assignee_id == w.ids["carla"]
    assert task.tenants == "Mandant A, Mandant B"
    assert task.due_on == due
    assert task.high
    assert task.created_by == "anna"
    page = client.get(f"/tasks/{task_id}").text
    assert "Erst prüfen,\ndann tauschen." in page

    answer = client.post(
        f"/tasks/{task_id}/edit",
        data=task_form(token, title="Neu", team="Netz", assignee=str(w.ids["anna"]),
                       status="wartet", waiting_for="Lieferant", due_on=""),
        follow_redirects=False,
    )  # fmt: skip
    assert answer.status_code == 303
    task = w.tasks.get(task_id)
    assert task is not None
    assert (task.status, task.waiting_for, task.assignee_id, task.due_on) == (
        "wartet", "Lieferant", w.ids["anna"], None
    )  # fmt: skip
    fields = [event.field for event in w.tasks.events(task_id)]
    assert fields == ["due_on", "contributor_added", "assignee", "status", "created"]
    assert ("Aufgabe anlegen", f"#{task_id} (Netz)") in audit(w)
    assert ("Aufgabe bearbeiten", f"#{task_id} (Netz)") in audit(w)


def test_form_errors_are_shown_at_the_field(world) -> None:
    client, w = world
    token = as_user(client, "anna")
    answer = client.post(
        "/tasks/new",
        data=task_form(token, title="", team="", due_on="31.02.2027"),
    )
    assert answer.status_code == 400
    assert "<title>Fehler:" in answer.text
    assert 'id="field-title-error"' in answer.text
    assert 'id="field-team-error"' in answer.text
    assert 'id="field-due_on-error"' in answer.text
    assert w.tasks.teams() == []


def test_assignee_must_be_selectable_in_the_team(world) -> None:
    client, w = world
    token = as_user(client, "anna")
    for name in ("carla", "dora", "emil"):  # anderes Sachgebiet, nie angemeldet, gesperrt
        answer = client.post(
            "/tasks/new", data=task_form(token, team="Betrieb", assignee=str(w.ids[name]))
        )
        assert answer.status_code == 400, name
        assert "nicht wählbar" in answer.text
    form = client.get("/tasks/new?team=Betrieb").text
    assert ">anna<" not in form  # Name steht mit Leerzeichen und Hinweis in der Zeile
    assert f'name="assignee" value="{w.ids["bert"]}"' in form
    # anna gehört zu Betrieb, ohne Einschränkung
    assert f'name="assignee" value="{w.ids["anna"]}"' in form
    assert f'name="assignee" value="{w.ids["carla"]}"' not in form
    assert f'name="assignee" value="{w.ids["dora"]}"' not in form
    assert f'name="assignee" value="{w.ids["emil"]}"' not in form


def test_without_a_team_nobody_is_selectable_even_admins(world) -> None:
    """Seit 3.48.0 zählt die Zugehörigkeit: Wer kein Sachgebiet hat, steht in keiner Auswahl und
    in keinem Board, auch ein Admin und auch ein Benutzer ohne Einschränkung nicht."""
    client, w = world
    w.users.set_teams("admin", None)
    w.users.set_teams("anna", ("Netz", "Stab"))  # „Stab“ ist offen: anna sieht alles
    token = as_user(client, "carla")  # auf Netz eingeschränkt
    form = client.get("/tasks/new?team=Netz").text
    assert f'name="assignee" value="{w.ids["anna"]}"' in form
    assert f'name="assignee" value="{w.ids["admin"]}"' not in form
    refused = client.post(
        "/tasks/new", data=task_form(token, team="Netz", assignee=str(w.ids["admin"]))
    )
    assert refused.status_code == 400
    assert "nicht wählbar" in refused.text
    # anna ist nicht eingeschränkt, sieht also Betrieb, ist dort aber nicht wählbar.
    token = as_user(client, "anna")
    assert client.get("/tasks/board?team=Betrieb").status_code == 200
    form = client.get("/tasks/new?team=Betrieb").text
    assert f'name="assignee" value="{w.ids["anna"]}"' not in form
    assert f'name="assignee" value="{w.ids["bert"]}"' in form
    board = client.get("/tasks/board?team=Betrieb").text
    assert ">admin</span>" not in board
    # Ein Sachgebiet ohne Mitglieder: Das Formular sagt, warum die Liste leer ist.
    empty = client.get("/tasks/new?team=Lager").text
    assert "Im Sachgebiet Lager ist niemand wählbar." in empty
    assert "Verwaltung → Benutzer" in empty
    assert "ist niemand wählbar" not in form
    # Wer schon verantwortlich ist, behält seine Zeile im Board.
    add_task(w, "Altlast", assignee_id=w.ids["admin"])
    assert ">admin</span>" in client.get("/tasks/board?team=Betrieb").text


def test_status_and_assign_from_the_board(world) -> None:
    client, w = world
    task_id = add_task(w, "Patchen", assignee_id=w.ids["bert"])
    token = as_user(client, "anna")
    back = "/tasks/board?team=Betrieb&view=kanban"
    answer = client.post(
        f"/tasks/{task_id}/status",
        data={"csrf_token": token, "status": "in_arbeit", "back": back},
        follow_redirects=False,
    )
    assert answer.headers["location"] == back + "&msg=status"
    answer = client.post(
        f"/tasks/{task_id}/assign",
        data={"csrf_token": token, "assignee": str(w.ids["anna"]), "back": "https://evil.example/"},
        follow_redirects=False,
    )
    assert answer.headers["location"] == f"/tasks/{task_id}?msg=assigned"
    task = w.tasks.get(task_id)
    assert task is not None
    assert (task.status, task.assignee_id) == ("in_arbeit", w.ids["anna"])
    bad = client.post(
        f"/tasks/{task_id}/assign",
        data={"csrf_token": token, "assignee": str(w.ids["carla"]), "back": ""},
    )
    assert bad.status_code == 400


def test_board_rows_and_kanban(world) -> None:
    client, w = world
    yesterday = utc_now().date() - timedelta(days=1)
    add_task(w, "Alt", assignee_id=w.ids["bert"], due_on=yesterday)
    add_task(w, "Frei")
    add_task(w, "Anderes Sachgebiet", team="Netz")
    as_user(client, "anna")
    rows = client.get("/tasks/board?team=Betrieb").text
    # „Frei“ hat keine verantwortliche Person (Altbestand): eigene Zeile oben, gekennzeichnet.
    assert "Niemand" not in rows
    assert 'class="person-row unassigned"' in rows
    assert rows.index("Ohne Verantwortlichen</span>") < rows.index(">bert</span>")
    assert ">bert</span>" in rows
    assert "<span data-overdue>1</span> überfällig" in rows
    assert "<strong>überfällig</strong> seit" in rows
    assert "Anderes Sachgebiet" not in rows
    assert ">carla</span>" not in rows  # nicht im Sachgebiet Betrieb
    kanban = client.get("/tasks/board?team=Betrieb&view=kanban").text
    assert 'id="lane-erledigt"' in kanban
    assert "Alt" in kanban
    assert "Frei" in kanban


def test_done_tasks_move_to_the_archive_after_14_days(world) -> None:
    client, w = world
    recent = add_task(w, "Gerade erledigt", status="erledigt")
    old = add_task(w, "Lange erledigt", status="erledigt")
    with w.database.transaction() as conn:
        conn.execute(
            "UPDATE tasks SET done_at = ? WHERE id = ?",
            (to_db_timestamp(utc_now() - timedelta(days=15)), old),
        )
    as_user(client, "anna")
    board = client.get("/tasks/board?team=Betrieb&view=kanban").text
    assert "Gerade erledigt" in board
    assert "Lange erledigt" not in board
    archive = client.get("/tasks/archive").text
    assert "Lange erledigt" in archive
    assert "Gerade erledigt" not in archive
    assert "1 Aufgabe<" in archive
    assert "Lange erledigt" not in client.get("/tasks/archive?q=nichts").text
    assert "Lange erledigt" in client.get("/tasks/archive?q=lange").text
    assert recent != old


def test_my_tasks_are_grouped_by_due_date(world) -> None:
    client, w = world
    today = utc_now().date()
    groups = {g.key: g for g in group_by_due([], today)}
    assert list(groups) == ["overdue", "today", "week", "later", "none"]
    add_task(w, "Vorgestern", assignee_id=w.ids["anna"], due_on=today - timedelta(days=2))
    add_task(w, "Ohne Datum", assignee_id=w.ids["anna"])
    add_task(w, "Nicht meine", assignee_id=w.ids["bert"])
    add_task(w, "Erledigt", assignee_id=w.ids["anna"], status="erledigt")
    as_user(client, "anna")
    page = client.get("/tasks/").text
    assert 'id="group-overdue"' in page
    assert 'id="group-none"' in page
    assert page.index("Vorgestern") < page.index("Ohne Datum")
    assert "Nicht meine" not in page
    assert ">Erledigt</a>" not in page
    assert 'Meine Aufgaben <span class="muted">(2)</span>' in page


def test_checklist_and_comments(world) -> None:
    client, w = world
    task_id = add_task(w, "Umzug")
    token = as_user(client, "anna")
    for text in ("Eins", "Zwei"):
        client.post(f"/tasks/{task_id}/checklist", data={"csrf_token": token, "text": text})
    items = w.tasks.checklist(task_id)
    assert [item.text for item in items] == ["Eins", "Zwei"]
    client.post(
        f"/tasks/{task_id}/checklist/{items[1].id}/move",
        data={"csrf_token": token, "direction": "up"},
    )
    assert [item.text for item in w.tasks.checklist(task_id)] == ["Zwei", "Eins"]
    client.post(f"/tasks/{task_id}/checklist/{items[0].id}/toggle", data={"csrf_token": token})
    assert [item.done for item in w.tasks.checklist(task_id)] == [False, True]
    client.post(f"/tasks/{task_id}/checklist/{items[1].id}/delete", data={"csrf_token": token})
    assert [item.text for item in w.tasks.checklist(task_id)] == ["Eins"]
    empty = client.post(
        f"/tasks/{task_id}/checklist", data={"csrf_token": token, "text": " "},
        follow_redirects=False,
    )  # fmt: skip
    assert "msg=empty" in empty.headers["location"]

    client.post(f"/tasks/{task_id}/comments", data={"csrf_token": token, "text": "Erledige ich"})
    comment = w.tasks.comments(task_id)[0]
    assert (comment.author_id, comment.text) == (w.ids["anna"], "Erledige ich")
    page = client.get(f"/tasks/{task_id}").text
    assert 'Checkliste <span class="muted">(1/1)</span>' in page
    # Ein anderer Benutzer löscht den Kommentar nicht, auch nicht ein Admin.
    other = as_user(client, "admin")
    denied = client.post(
        f"/tasks/{task_id}/comments/{comment.id}/delete", data={"csrf_token": other}
    )
    assert denied.status_code == 403
    token = as_user(client, "anna")
    client.post(f"/tasks/{task_id}/comments/{comment.id}/delete", data={"csrf_token": token})
    assert w.tasks.comments(task_id) == []
    actions = [action for action, _ in audit(w)]
    assert "Aufgabe: kommentieren" in actions
    assert "Aufgabe: Kommentar löschen" in actions
    assert all("Erledige" not in target for _, target in audit(w))


def test_delete_needs_the_confirmation_page(world) -> None:
    client, w = world
    task_id = add_task(w, "Weg damit")
    w.tasks.add_item(task_id, "Punkt", now=utc_now())
    token = as_user(client, "anna")
    page = client.get(f"/tasks/{task_id}/delete").text
    assert "Endgültig löschen" in page
    assert "1 Punkt" in page
    assert client.post(f"/tasks/{task_id}/delete", data={}).status_code == 403  # ohne CSRF
    answer = client.post(
        f"/tasks/{task_id}/delete", data={"csrf_token": token}, follow_redirects=False
    )
    assert answer.status_code == 303
    assert w.tasks.get(task_id) is None
    assert w.tasks.checklist(task_id) == []
    assert ("Aufgabe löschen", f"#{task_id} (Betrieb)") in audit(w)


def test_hint_without_notification_channel(world) -> None:
    client, w = world
    give_receiver(w, "anna")
    add_task(w, "Für bert", assignee_id=w.ids["bert"])
    add_task(w, "Für anna", assignee_id=w.ids["anna"])
    as_user(client, "anna")
    board = client.get("/tasks/board?team=Betrieb").text
    assert board.count("erhält keine Benachrichtigung") >= 2  # Zeile und Karte von bert
    assert "Benachrichtigungen aus" not in board
    form = client.get("/tasks/new?team=Betrieb").text
    assert "bell-slash" not in form  # Symbol als SVG, nicht als Name
    assert "erhält keine Benachrichtigung" in form
    mine = client.get("/tasks/").text
    assert "Du erhältst keine Benachrichtigung" not in mine
    as_user(client, "bert")
    mine = client.get("/tasks/").text
    assert "Du erhältst keine Benachrichtigung" in mine
    assert 'href="/account/notifications"' in mine


def test_monitoring_off_shows_one_notice_instead(tmp_path: Path) -> None:
    settings = load_settings({**base_env(tmp_path), "APPS_DISABLED": "monitoring"})
    with make_client(settings) as client:
        w = build_world(settings)
        add_task(w, "Für bert", assignee_id=w.ids["bert"])
        as_user(client, "bert")
        mine = client.get("/tasks/").text
        assert "Benachrichtigungen aus: Anwendung Monitoring ist abgeschaltet" in mine
        assert "Du erhältst keine Benachrichtigung" not in mine
        board = client.get("/tasks/board?team=Betrieb").text
        assert "Benachrichtigungen aus: Anwendung Monitoring ist abgeschaltet" in board
        assert "erhält keine Benachrichtigung" not in board
