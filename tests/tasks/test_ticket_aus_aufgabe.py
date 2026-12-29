"""Seit 3.47.0: Aufgaben, Stufe 3 - Ticket aus einer Aufgabe.

„Ticket anlegen“ an der Aufgabe öffnet die Anwendung Tickets ohne
Vorausfüllung; die Aufgabe geht nur als Herkunft mit. Nach dem Anlegen steht das Ticket an der
Aufgabe (Abschnitt „Tickets“, Kommentar des Portals), danach zurück zur Aufgabe.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal import teamscope
from infraportal.config import load_settings
from infraportal.repository import ROLE_USER, ROLE_VIEWER
from infraportal.suggestions import SuggestionStore
from infraportal.web import create_app

from ..conftest import base_env, give_pat, only_apps
from ..tickets.test_tickets import BASE, CHAIN_ALPHA, FakeAzure
from .helpers import World, add_task, as_user, build_world

CHAIN = "l0=100&l1=110&l2=111"


def env(tmp_path: Path, **more: str) -> dict[str, str]:
    return {
        **base_env(tmp_path),
        "AZDO_URL": BASE,
        "AZDO_PAT": "p" * 52,
        "TICKETS_EPICS": "100",
        **more,
    }


def start(settings, azure: FakeAzure) -> Iterator[tuple[TestClient, World]]:
    app = create_app(settings, start_scheduler=False, work_items=azure)
    with TestClient(app, base_url="https://portal.example.test") as client:
        w = build_world(settings)
        SuggestionStore(w.database, settings.enabled_apps).add("tenants", ["Mandant A"])
        # anna und carla (Netz) legen Tickets an, bert (Betrieb) liest dort nur.
        w.users.set_app_role("anna", "tickets", ROLE_USER)
        w.users.set_app_role("carla", "tickets", ROLE_USER)
        w.users.set_app_role("bert", "tickets", ROLE_VIEWER)
        # Ein Ticket legt nur an, wer ein eigenes Zugriffstoken hinterlegt hat.
        give_pat(settings, "admin", "anna", "carla")
        yield client, w


@pytest.fixture
def azure() -> FakeAzure:
    return FakeAzure()


@pytest.fixture
def world(tmp_path: Path, azure: FakeAzure) -> Iterator[tuple[TestClient, World]]:
    yield from start(load_settings(env(tmp_path)), azure)


def ticket(token: str, **changes: object) -> dict:
    return {
        "csrf_token": token,
        **CHAIN_ALPHA,
        "title": "Freigabe im Netz beantragen",
        "description": "Nur was das andere Team braucht.",
        "tenants": ["Mandant A"],
        "assigned_to": "",
        "due": "",
        **changes,
    }


def orders(world: World) -> list[tuple[int, int | None]]:
    with closing(sqlite3.connect(world.settings.database_path)) as conn:
        return conn.execute(
            "SELECT work_item_id, task_id FROM ticket_orders ORDER BY id"
        ).fetchall()


def test_button_only_for_those_who_may_create_tickets(world) -> None:
    client, w = world
    task = add_task(w, "Firewall für srv-app01 öffnen", assignee_id=w.ids["bert"])
    as_user(client, "anna")
    page = client.get(f"/tasks/{task}").text
    assert f'<a class="button page-action" href="/tickets/?task={task}">Ticket anlegen</a>' in page
    assert "Noch kein Ticket an dieser Aufgabe." in page
    # bert liest in Tickets nur, emil-artige Benutzer ohne Tickets ebenso: kein Knopf.
    as_user(client, "bert")
    page = client.get(f"/tasks/{task}").text
    assert "Ticket anlegen" not in page
    # Seit 3.51.0 sieht bert den Abschnitt trotzdem: Als verantwortliche Person darf er eine
    # Ticketnummer von Hand vermerken (test_ticket_vermerken.py).
    assert 'id="tickets"' in page
    assert 'name="number"' in page
    w.users.set_app_role("bert", "tickets", "none")
    as_user(client, "bert")
    assert "Ticket anlegen" not in client.get(f"/tasks/{task}").text


def test_the_form_opens_empty_and_carries_only_the_origin(world) -> None:
    client, w = world
    task = add_task(w, "Firewall öffnen", description="Geheimnis der Aufgabe", tenants="Mandant A")
    as_user(client, "anna")
    start_page = client.get(f"/tickets/?task={task}").text
    assert f'Ticket zur Aufgabe <a href="/tasks/{task}">Firewall öffnen</a>' in start_page
    assert f'<input type="hidden" name="task" value="{task}">' in start_page
    form = client.get(f"/tickets/?{CHAIN}&task={task}").text
    # Auswahl, Neuladen und Formular tragen die Herkunft weiter.
    assert form.count(f'<input type="hidden" name="task" value="{task}">') == 3
    # Nichts aus der Aufgabe ist vorbelegt.
    assert 'name="title" value=""' in form
    assert 'maxlength="20000"></textarea>' in form
    assert "Geheimnis der Aufgabe" not in form
    assert " checked" not in form
    # Neuladen behält die Herkunft.
    token = as_user(client, "anna")
    answer = client.post(
        "/tickets/reload",
        data={"csrf_token": token, **CHAIN_ALPHA, "task": str(task)},
        follow_redirects=False,
    )
    assert answer.headers["location"] == f"/tickets/?{CHAIN}&task={task}&msg=reloaded"


def test_the_origin_must_exist_and_be_visible(world, azure: FakeAzure) -> None:
    client, w = world
    task = add_task(w, "Im Betrieb")
    token = as_user(client, "anna")
    assert client.get("/tickets/?task=999").status_code == 404
    assert client.get("/tickets/?task=abc").status_code == 404
    assert client.post("/tickets/create", data=ticket(token, task="999")).status_code == 404
    # carla ist auf Netz eingeschränkt: Die Aufgabe aus Betrieb gibt es für sie nicht.
    token = as_user(client, "carla")
    assert client.get(f"/tickets/?task={task}").status_code == 404
    assert client.post("/tickets/create", data=ticket(token, task=str(task))).status_code == 404
    # Ohne Zugriff auf die Anwendung Aufgaben genauso.
    w.users.set_app_role("anna", "tasks", "none")
    token = as_user(client, "anna")
    assert client.get(f"/tickets/?task={task}").status_code == 404
    assert client.post("/tickets/create", data=ticket(token, task=str(task))).status_code == 404
    # Nur-Lesen in Tickets: keine Herkunft, und anlegen darf er ohnehin nicht.
    as_user(client, "bert")
    assert client.get(f"/tickets/?task={task}").status_code == 404
    assert azure.drafts == []
    assert orders(w) == []


def test_the_ticket_is_noted_on_the_task_and_leads_back(world, azure: FakeAzure) -> None:
    client, w = world
    task = add_task(w, "Firewall öffnen", description="Details nur hier")
    token = as_user(client, "anna")
    answer = client.post(
        "/tickets/create", data=ticket(token, task=str(task)), follow_redirects=False
    )
    assert answer.status_code == 303
    assert answer.headers["location"] == f"/tasks/{task}?tab=verweise&msg=ticket"
    (draft,) = azure.drafts
    # Das Ticket trägt nur, was im Formular stand.
    assert draft.title == "Freigabe im Netz beantragen"
    assert "Details nur hier" not in draft.description_html
    assert orders(w) == [(5001, task)]
    page = client.get(f"/tasks/{task}?msg=ticket").text
    assert "Das Ticket ist angelegt und an der Aufgabe vermerkt." in page
    assert 'Tickets <span class="muted">(1)</span>' in page
    assert f'<a href="{BASE}/Alpha/_workitems/edit/5001/" target="_blank"' in page
    assert "Ticket 5001 angelegt von anna" in page
    assert "<strong>Portal</strong>" in page
    # Den Kommentar des Portals löscht niemand, auch nicht, wer das Ticket angelegt hat.
    comment = w.tasks.comments(task)[0]
    assert comment.author_id is None
    assert f"/comments/{comment.id}/delete" not in page
    assert (
        client.post(
            f"/tasks/{task}/comments/{comment.id}/delete", data={"csrf_token": token}
        ).status_code
        == 403
    )
    event = w.tasks.events(task)[0]
    assert (event.title, event.new_value, event.actor) == ("Ticket angelegt", "5001", "anna")
    # Ein zweites Ticket: mit Skript kommt die Adresse der Aufgabe als nächstes Ziel.
    second = client.post(
        "/tickets/create", data=ticket(token, task=str(task)), headers={"X-Portal-Fetch": "1"}
    )
    assert second.json() == {
        "id": 5002,
        "url": f"{BASE}/Alpha/_workitems/edit/5002/",
        "next": f"/tasks/{task}?tab=verweise&msg=ticket",
    }
    page = client.get(f"/tasks/{task}").text
    assert 'Tickets <span class="muted">(2)</span>' in page
    assert page.index("edit/5002/") < page.index("edit/5001/")
    with closing(sqlite3.connect(w.settings.database_path)) as conn:
        target = conn.execute(
            "SELECT target FROM audit_log WHERE action = 'Aufgabe in Azure DevOps anlegen'"
            " ORDER BY id"
        ).fetchall()
    assert target[0][0].endswith(f"(aus Aufgabe #{task})")
    # Die Tabelle am Ticket sehen alle, die die Aufgabe sehen, auch ohne Rolle in Tickets.
    w.users.set_app_role("bert", "tickets", "none")
    as_user(client, "bert")
    page = client.get(f"/tasks/{task}").text
    assert "edit/5001/" in page
    assert "Ticket anlegen" not in page


def test_a_failed_input_keeps_the_origin(world, azure: FakeAzure) -> None:
    client, w = world
    task = add_task(w, "Firewall öffnen")
    token = as_user(client, "anna")
    answer = client.post("/tickets/create", data=ticket(token, task=str(task), title=" "))
    assert answer.status_code == 400
    assert f'<input type="hidden" name="task" value="{task}">' in answer.text
    assert "Ticket zur Aufgabe" in answer.text
    assert azure.drafts == []


def test_without_origin_tickets_work_as_before(world, azure: FakeAzure) -> None:
    client, w = world
    task = add_task(w, "Unbeteiligt")
    token = as_user(client, "anna")
    page = client.get(f"/tickets/?{CHAIN}").text
    assert 'name="task"' not in page
    assert "Ticket zur Aufgabe" not in page
    answer = client.post("/tickets/create", data=ticket(token), follow_redirects=False)
    assert answer.headers["location"] == f"/tickets/?{CHAIN}&created=1"
    assert orders(w) == [(5001, None)]
    assert w.tasks.comments(task) == []
    assert "Unbeteiligt" not in client.get("/tickets/orders").text


def test_a_deleted_task_leaves_the_order(world) -> None:
    client, w = world
    task = add_task(w, "Firewall öffnen")
    token = as_user(client, "anna")
    client.post("/tickets/create", data=ticket(token, task=str(task)))
    assert orders(w) == [(5001, task)]
    client.post(f"/tasks/{task}/delete", data={"csrf_token": token})
    assert orders(w) == [(5001, None)]
    # Eine neue Aufgabe erbt nichts, auch wenn SQLite die Nummer wieder vergibt.
    again = add_task(w, "Neu")
    assert "edit/5001/" not in client.get(f"/tasks/{again}").text
    assert "#5001</a>" in client.get("/tickets/orders").text


def test_orders_are_not_filtered_by_team_but_by_who_created_them(world) -> None:
    """``ticket_orders`` hängt per Fremdschlüssel an ``tasks``, wird aber nie nach Sachgebiet
    gefiltert. Seit 4.7.0 zeigt „Angelegt“ jedem die selbst angelegten Tickets, Admins alle."""
    client, w = world
    task = add_task(w, "Im Betrieb")
    token = as_user(client, "anna")
    client.post("/tickets/create", data=ticket(token, task=str(task)))
    assert "#5001</a>" in client.get("/tickets/orders").text
    # carla ist auf Netz eingeschränkt: das fremde Ticket nicht, das eigene schon.
    token = as_user(client, "carla")
    assert "#5001</a>" not in client.get("/tickets/orders").text
    client.post("/tickets/create", data=ticket(token))
    page = client.get("/tickets/orders").text
    assert "#5002</a>" in page
    assert "#5001</a>" not in page
    as_user(client, "admin")
    page = client.get("/tickets/orders").text
    assert "#5001</a>" in page
    assert "#5002</a>" in page
    # Der Abschnitt „Tickets“ an der Aufgabe nennt das Ticket weiter jedem, der sie sieht.
    assert "edit/5001/" in client.get(f"/tasks/{task}").text
    with teamscope.restricted(["Netz"]), w.database.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM ticket_orders").fetchone()[0] == 2
        assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM task_links").fetchone()[0] == 0


def test_without_the_tasks_app_the_origin_is_ignored(tmp_path: Path, azure: FakeAzure) -> None:
    settings = load_settings(env(tmp_path, **only_apps("tickets")))
    for client, w in start(settings, azure):
        token = as_user(client, "admin")
        page = client.get(f"/tickets/?{CHAIN}&task=1")
        assert page.status_code == 200
        assert 'name="task"' not in page.text
        answer = client.post(
            "/tickets/create", data=ticket(token, task="1"), follow_redirects=False
        )
        assert answer.headers["location"] == f"/tickets/?{CHAIN}&created=1"
        assert orders(w) == [(5001, None)]


def test_without_azure_devops_the_number_has_no_link(tmp_path: Path) -> None:
    settings = load_settings(base_env(tmp_path))
    app = create_app(settings, start_scheduler=False)
    with TestClient(app, base_url="https://portal.example.test") as client:
        w = build_world(settings)
        task = add_task(w, "Alt")
        with w.database.transaction() as conn:
            conn.execute(
                "INSERT INTO ticket_orders (created_at, username, work_item_id, project,"
                " parent_id, path, title, tenants, assigned_to, task_id)"
                " VALUES ('2026-12-01T08:00:00Z', 'anna', 77, 'Alpha', 1, 'Epic', 'T', '', '', ?)",
                (task,),
            )
        as_user(client, "admin")
        page = client.get(f"/tasks/{task}").text
        assert '<td data-label="Ticket">#77</td>' in page
        assert "_workitems" not in page
