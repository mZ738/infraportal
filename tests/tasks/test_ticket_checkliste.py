"""Seit 3.59.0: Tickets als Punkte der Checkliste einer Aufgabe.

Beim Anlegen eines Tickets aus der Aufgabe und beim Vermerken von Hand lässt sich wählen, ob
das Ticket ein Punkt der Checkliste wird. Der Punkt hakt sich ab, sobald das Ticket in Azure
DevOps erledigt oder geschlossen ist; von Hand geht das nicht. Dazu wählbar, je Aufgabe: was
geschieht, wenn ein Ticket den letzten offenen Punkt abhakt (nichts, Aufgabe erledigen, Aufgabe
bei 90 % zur Prüfung).
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import load_settings
from infraportal.db import latest_schema_version, utc_now
from infraportal.repository import ROLE_USER
from infraportal.suggestions import SuggestionStore
from infraportal.tasklinks import AFTER_FORM_CHOICES, after_choice
from infraportal.tasks.models import (
    AFTER_DONE,
    AFTER_REVIEW,
    AFTER_TITLES,
    MAX_ITEMS,
    STATUS_DONE,
    STATUS_OPEN,
)
from infraportal.tasks.ticketsync import TicketSync
from infraportal.tickets import facts as facts_module
from infraportal.tickets.facts import TicketFactsCache
from infraportal.web import create_app

from ..conftest import base_env, give_pat
from ..tickets.test_tickets import BASE, CHAIN_ALPHA, FakeAzure, item
from .helpers import World, add_task, as_user, build_world


class Azure(FakeAzure):
    """Wie FakeAzure, dazu die Zustände je Typ mit Kategorie (Work Item Type States)."""

    states: tuple[tuple[str, str], ...] = ()

    def type_states(self, project: str, work_item_type: str) -> list[tuple[str, str]]:
        return list(self.states)


@pytest.fixture
def azure() -> Azure:
    found = Azure()
    found.items[123456] = item(123456, "Fehler", "Drucker im Lager")
    found.items[234567] = item(234567, "Aufgabe", "Kabel bestellen")
    return found


@pytest.fixture
def world(
    tmp_path: Path, azure: Azure, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[TestClient, World]]:
    # Ohne Zwischenspeicher: Jeder Aufruf liest den Zustand der Tickets neu.
    monkeypatch.setattr(facts_module, "KEEP_SECONDS", 0.0)
    settings = load_settings(
        {**base_env(tmp_path), "AZDO_URL": BASE, "AZDO_PAT": "p" * 52, "TICKETS_EPICS": "100"}
    )
    app = create_app(settings, start_scheduler=False, work_items=azure)
    with TestClient(app, base_url="https://portal.example.test") as client:
        w = build_world(settings)
        SuggestionStore(w.database, settings.enabled_apps).add("tenants", ["Mandant A"])
        w.users.set_app_role("anna", "tickets", ROLE_USER)
        # Ein Ticket legt nur an, wer ein eigenes Zugriffstoken hinterlegt hat.
        give_pat(settings, "admin", "anna")
        yield client, w


def note(client: TestClient, token: str, task: int, number: int, **more: str):
    return client.post(
        f"/tasks/{task}/tickets",
        data={"csrf_token": token, "number": str(number), **more},
        follow_redirects=False,
    )


def close(azure: Azure, number: int, state: str = "Closed") -> None:
    azure.items[number]["fields"]["System.State"] = state


def items(world: World, task: int) -> list[tuple[str, bool, int | None]]:
    return [(i.text, i.done, i.ticket) for i in world.tasks.checklist(task)]


# --- Erledigt oder geschlossen ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("state", "closed"),
    [
        ("Active", False),
        ("New", False),
        ("Closed", True),
        ("Done", True),
        ("Resolved", True),
        ("Geschlossen", True),
        ("Erledigt", True),
        ("Removed", False),
        ("", False),
    ],
)
def test_without_categories_the_name_of_the_state_decides(state: str, closed: bool) -> None:
    azure = FakeAzure()
    azure.items[123456] = item(123456, "Fehler", "Drucker im Lager", state=state)
    found = TicketFactsCache(azure, lambda: [])([123456])
    assert found is not None
    assert found[123456].closed is closed


def test_the_category_of_the_state_decides_when_the_server_knows_it(azure: Azure) -> None:
    azure.states = (
        ("In Umsetzung", "InProgress"),
        ("Abgenommen", "Completed"),
        ("Gelöst", "Resolved"),
        ("Verworfen", "Removed"),
        ("Closed", "InProgress"),
    )
    cache = TicketFactsCache(azure, lambda: [], clock=iter(range(0, 10_000, 500)).__next__)
    for state, closed in [
        ("In Umsetzung", False),
        ("Abgenommen", True),
        ("gelöst", True),
        ("Verworfen", False),
        # Die Kategorie gilt vor dem Namen.
        ("Closed", False),
    ]:
        close(azure, 123456, state)
        found = cache([123456])
        assert found is not None
        assert found[123456].closed is closed, state


def test_form_choices_and_task_setting_agree() -> None:
    assert [after_choice(value) for value, _ in AFTER_FORM_CHOICES] == list(AFTER_TITLES)
    assert [title for _, title in AFTER_FORM_CHOICES] == list(AFTER_TITLES.values())
    assert after_choice("") is None
    assert after_choice("unsinn") is None


def test_schema_has_the_new_columns(world) -> None:
    _, w = world
    assert latest_schema_version() >= 83
    with closing(sqlite3.connect(w.settings.database_path)) as conn:
        assert "ticket" in [row[1] for row in conn.execute("PRAGMA table_info(task_checklist)")]
        assert "after_tickets" in [row[1] for row in conn.execute("PRAGMA table_info(tasks)")]


# --- Vermerken als Punkt ----------------------------------------------------------------------


def test_a_noted_ticket_becomes_an_item_only_when_chosen(world) -> None:
    client, w = world
    task = add_task(w, "Drucker tauschen", assignee_id=w.ids["anna"])
    token = as_user(client, "anna")
    page = client.get(f"/tasks/{task}").text
    assert 'name="checklist" value="1"' in page
    assert '<option value="">wie eingestellt: Nichts weiter</option>' in page
    assert note(client, token, task, 234567).status_code == 303
    assert items(w, task) == []
    answer = note(client, token, task, 123456, checklist="1")
    assert answer.headers["location"] == f"/tasks/{task}?tab=verweise&msg=ticket_noted"
    # Der Titel kommt aus Azure DevOps.
    assert items(w, task) == [("Ticket #123456: Drucker im Lager", False, 123456)]
    page = client.get(f"/tasks/{task}").text
    assert "hakt sich mit dem Ticket ab" in page
    assert "Zustand Active" in page
    # Kein Knopf zum Abhaken, und der Aufruf von Hand findet den Punkt nicht.
    (bound,) = w.tasks.checklist(task)
    assert f"/checklist/{bound.id}/toggle" not in page
    answer = client.post(
        f"/tasks/{task}/checklist/{bound.id}/toggle",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert answer.status_code == 404
    assert items(w, task)[0][1] is False


def test_without_a_readable_ticket_the_item_carries_only_the_number(world, azure: Azure) -> None:
    client, w = world
    task = add_task(w, "Drucker tauschen", assignee_id=w.ids["anna"])
    token = as_user(client, "anna")
    note(client, token, task, 654321, checklist="1")
    assert items(w, task) == [("Ticket #654321", False, 654321)]
    page = client.get(f"/tasks/{task}").text
    assert "Zustand nicht lesbar" in page
    azure.fail = "read"
    assert client.get(f"/tasks/{task}").status_code == 200
    assert items(w, task) == [("Ticket #654321", False, 654321)]


def test_a_full_checklist_keeps_the_note_and_says_so(world) -> None:
    client, w = world
    task = add_task(w, "Drucker tauschen", assignee_id=w.ids["anna"])
    for number in range(MAX_ITEMS):
        w.tasks.add_item(task, f"Punkt {number}", now=utc_now())
    token = as_user(client, "anna")
    answer = note(client, token, task, 123456, checklist="1")
    assert answer.headers["location"] == f"/tasks/{task}?tab=verweise&msg=ticket_noted_full"
    assert [t.number for t in w.tasks.noted_tickets(task)] == [123456]
    assert all(ticket is None for _, _, ticket in items(w, task))
    assert "nicht als Punkt" in client.get(f"/tasks/{task}?msg=ticket_noted_full").text


def test_removing_the_note_removes_the_item(world) -> None:
    client, w = world
    task = add_task(w, "Drucker tauschen", assignee_id=w.ids["anna"])
    token = as_user(client, "anna")
    w.tasks.add_item(task, "Raum aufschließen", now=utc_now())
    note(client, token, task, 123456, checklist="1")
    assert len(items(w, task)) == 2
    client.post(
        f"/tasks/{task}/tickets/123456/delete", data={"csrf_token": token}, follow_redirects=False
    )
    assert items(w, task) == [("Raum aufschließen", False, None)]


# --- Abhaken mit dem Ticket ----------------------------------------------------------------


def test_the_item_follows_the_ticket_when_the_task_is_opened(world, azure: Azure) -> None:
    client, w = world
    task = add_task(w, "Drucker tauschen", assignee_id=w.ids["anna"])
    token = as_user(client, "anna")
    w.tasks.add_item(task, "Raum aufschließen", now=utc_now())
    note(client, token, task, 123456, checklist="1")
    assert w.tasks.get(task).percent == 0
    close(azure, 123456)
    page = client.get(f"/tasks/{task}").text
    assert items(w, task)[1] == ("Ticket #123456: Drucker im Lager", True, 123456)
    assert 'Checkliste <span class="muted">(1/2)</span>' in page
    found = w.tasks.get(task)
    assert (found.percent, found.status) == (50, STATUS_OPEN)
    # Wieder geöffnet: Der Haken geht zurück.
    close(azure, 123456, "Active")
    client.get(f"/tasks/{task}")
    assert items(w, task)[1][1] is False
    events = [(e.actor, e.old_value, e.new_value) for e in w.tasks.events(task)]
    assert ("Portal", "0 %", "50 %") in events
    assert ("Portal", "50 %", "0 %") in events


def test_nothing_further_happens_without_a_choice(world, azure: Azure) -> None:
    client, w = world
    task = add_task(w, "Drucker tauschen", assignee_id=w.ids["anna"])
    token = as_user(client, "anna")
    note(client, token, task, 123456, checklist="1")
    close(azure, 123456)
    client.get(f"/tasks/{task}")
    found = w.tasks.get(task)
    assert (found.percent, found.status, found.in_review) == (100, STATUS_OPEN, False)
    assert w.tasks.comments(task) == []


def test_the_task_is_done_when_the_last_item_is_checked_by_a_ticket(world, azure: Azure) -> None:
    client, w = world
    task = add_task(w, "Drucker tauschen", assignee_id=w.ids["anna"])
    token = as_user(client, "anna")
    w.tasks.add_item(task, "Raum aufschließen", now=utc_now())
    note(client, token, task, 123456, checklist="1", after="erledigt")
    assert w.tasks.get(task).after_tickets == AFTER_DONE
    close(azure, 123456)
    client.get(f"/tasks/{task}")
    # Ein Punkt von Hand ist noch offen: Es geschieht nichts weiter.
    assert w.tasks.get(task).status == STATUS_OPEN
    assert w.tasks.comments(task) == []
    # Ohne den offenen Punkt und mit einem zweiten Ticket: erst das letzte erledigt die Aufgabe.
    (manual, _) = w.tasks.checklist(task)
    w.tasks.toggle_item(task, manual.id, now=utc_now())
    assert w.tasks.get(task).status == STATUS_OPEN
    note(client, token, task, 234567, checklist="1")
    close(azure, 234567, "Done")
    page = client.get(f"/tasks/{task}").text
    found = w.tasks.get(task)
    assert (found.status, found.percent) == (STATUS_DONE, 100)
    (comment,) = w.tasks.comments(task)
    assert comment.author_id is None
    assert comment.text == "Ticket #234567 erledigt: Aufgabe automatisch erledigt"
    assert "Ticket #234567 erledigt: Aufgabe automatisch erledigt" in page
    assert ("Portal", "Offen", "Erledigt") in [
        (e.actor, e.old_value, e.new_value) for e in w.tasks.events(task)
    ]
    # Erledigte Aufgaben gleicht das Portal nicht mehr ab.
    close(azure, 234567, "Active")
    client.get(f"/tasks/{task}")
    assert w.tasks.get(task).status == STATUS_DONE
    assert all(done for _, done, _ in items(w, task))


def test_for_review_the_task_stays_open_at_ninety_percent(world, azure: Azure) -> None:
    client, w = world
    task = add_task(w, "Drucker tauschen", assignee_id=w.ids["anna"])
    token = as_user(client, "anna")
    note(client, token, task, 123456, checklist="1", after="pruefung")
    assert w.tasks.get(task).after_tickets == AFTER_REVIEW
    close(azure, 123456)
    page = client.get(f"/tasks/{task}").text
    found = w.tasks.get(task)
    assert (found.status, found.percent, found.in_review) == (STATUS_OPEN, 90, True)
    assert "<strong>Zur Prüfung:</strong>" in page
    (comment,) = w.tasks.comments(task)
    assert comment.text == (
        "Ticket #123456 erledigt: Aufgabe zur Prüfung, Fortschritt 90 %."
        " Bitte prüfen und erledigen."
    )
    # Ein zweites Öffnen schreibt keinen zweiten Kommentar.
    client.get(f"/tasks/{task}")
    assert len(w.tasks.comments(task)) == 1
    # Erledigen bleibt Handarbeit und zählt dann als 100 %.
    client.post(
        f"/tasks/{task}/status",
        data={"csrf_token": token, "status": STATUS_DONE, "waiting_for": "", "back": ""},
        follow_redirects=False,
    )
    assert w.tasks.get(task).percent == 100


def test_several_tickets_with_different_choices(world, azure: Azure) -> None:
    """Mehrere Tickets an einer Aufgabe: Punkt ja oder nein je Ticket, „danach“ je Aufgabe.
    Die letzte ausdrückliche Auswahl gilt; „wie eingestellt“ ändert nichts."""
    client, w = world
    azure.items[345678] = item(345678, "Aufgabe", "Ohne Punkt")
    task = add_task(w, "Drucker tauschen", assignee_id=w.ids["anna"])
    token = as_user(client, "anna")
    note(client, token, task, 123456, checklist="1", after="erledigt")
    note(client, token, task, 345678, after="")
    assert w.tasks.get(task).after_tickets == AFTER_DONE
    note(client, token, task, 234567, checklist="1", after="pruefung")
    found = w.tasks.get(task)
    assert (found.after_tickets, found.ticket_items, found.items_total) == (AFTER_REVIEW, 2, 2)
    assert '<option value="">wie eingestellt: Aufgabe zur Prüfung (90 %)</option>' in (
        client.get(f"/tasks/{task}").text
    )
    # Das Ticket ohne Punkt zählt nicht, auch wenn es geschlossen ist.
    close(azure, 345678)
    close(azure, 123456)
    client.get(f"/tasks/{task}")
    found = w.tasks.get(task)
    assert (found.items_done, found.percent, found.in_review) == (1, 50, False)
    assert w.tasks.comments(task) == []
    close(azure, 234567)
    client.get(f"/tasks/{task}")
    found = w.tasks.get(task)
    assert (found.status, found.percent, found.in_review) == (STATUS_OPEN, 90, True)
    # „Nichts weiter“ setzt zurück: Dann zählt die Checkliste wieder voll.
    note(client, token, task, 456789, after="nichts")
    assert w.tasks.get(task).percent == 100


def test_the_setting_is_changed_on_the_task_by_those_who_may_edit(world) -> None:
    client, w = world
    task = add_task(w, "Drucker tauschen", assignee_id=w.ids["bert"])
    token = as_user(client, "anna")
    note(client, token, task, 123456, checklist="1")
    page = client.get(f"/tasks/{task}").text
    assert f'action="/tasks/{task}/after-tickets"' in page
    answer = client.post(
        f"/tasks/{task}/after-tickets",
        data={"csrf_token": token, "after": AFTER_REVIEW},
        follow_redirects=False,
    )
    assert answer.headers["location"] == f"/tasks/{task}?msg=after_saved"
    assert w.tasks.get(task).after_tickets == AFTER_REVIEW
    assert ("Nichts weiter", "Aufgabe zur Prüfung (90 %)") in [
        (e.old_value, e.new_value) for e in w.tasks.events(task)
    ]
    answer = client.post(
        f"/tasks/{task}/after-tickets",
        data={"csrf_token": token, "after": "unsinn"},
        follow_redirects=False,
    )
    assert answer.status_code == 400
    # bert ist verantwortlich, liest aber nur: Er sieht die Einstellung, ändert sie nicht.
    token = as_user(client, "bert")
    page = client.get(f"/tasks/{task}").text
    assert "/after-tickets" not in page
    assert "Wenn ein Ticket den letzten offenen Punkt abhakt: Aufgabe zur Prüfung (90 %)." in page
    answer = client.post(
        f"/tasks/{task}/after-tickets",
        data={"csrf_token": token, "after": AFTER_DONE},
        follow_redirects=False,
    )
    assert answer.status_code == 403
    assert w.tasks.get(task).after_tickets == AFTER_REVIEW


# --- Ticket aus der Aufgabe -------------------------------------------------------------------


def test_a_ticket_created_from_the_task_can_become_an_item(world, azure: Azure) -> None:
    client, w = world
    task = add_task(w, "Firewall öffnen", assignee_id=w.ids["anna"])
    token = as_user(client, "anna")
    form = client.get(f"/tickets/?task={task}&l0=100&l1=110&l2=111").text
    assert 'name="checklist" value="1"' in form
    assert '<option value="">wie an der Aufgabe eingestellt</option>' in form
    assert '<option value="pruefung">Aufgabe zur Prüfung (90 %)</option>' in form
    data = {
        "csrf_token": token,
        **CHAIN_ALPHA,
        "title": "Freigabe im Netz beantragen",
        "description": "",
        "tenants": ["Mandant A"],
        "assigned_to": "",
        "due": "",
        "task": str(task),
    }
    # Ohne Auswahl bleibt es beim Vermerk.
    client.post("/tickets/create", data=data, follow_redirects=False)
    assert items(w, task) == []
    answer = client.post(
        "/tickets/create",
        data={**data, "title": "Regel prüfen lassen", "checklist": "1", "after": "erledigt"},
        follow_redirects=False,
    )
    assert answer.headers["location"] == f"/tasks/{task}?tab=verweise&msg=ticket"
    assert items(w, task) == [("Ticket #5002: Regel prüfen lassen", False, 5002)]
    assert w.tasks.get(task).after_tickets == AFTER_DONE
    azure.items[5002] = item(5002, "Aufgabe", "Regel prüfen lassen", state="Closed")
    client.get(f"/tasks/{task}")
    assert w.tasks.get(task).status == STATUS_DONE


def test_without_a_task_the_form_offers_nothing(world) -> None:
    client, _ = world
    as_user(client, "anna")
    form = client.get("/tickets/?l0=100&l1=110&l2=111&new=1").text
    assert 'name="title"' in form
    assert 'name="checklist"' not in form
    assert 'name="after"' not in form


# --- Abgleich im Hintergrund ------------------------------------------------------------------


def test_the_background_run_checks_items_nobody_opens(world, azure: Azure) -> None:
    client, w = world
    first = add_task(w, "Drucker tauschen", assignee_id=w.ids["anna"])
    second = add_task(w, "Kabel legen", assignee_id=w.ids["anna"])
    token = as_user(client, "anna")
    note(client, token, first, 123456, checklist="1", after="erledigt")
    note(client, token, second, 123456, checklist="1")
    note(client, token, second, 234567, checklist="1")
    sync = TicketSync(
        w.tasks, TicketFactsCache(azure, lambda: []), utc_now, lambda: utc_now().date()
    )
    assert sync.run() == []
    close(azure, 123456)
    assert sorted(sync.run()) == [first, second]
    assert w.tasks.get(first).status == STATUS_DONE
    found = w.tasks.get(second)
    assert (found.status, found.items_done, found.items_total) == (STATUS_OPEN, 1, 2)
    # Nichts mehr zu tun, und ohne Antwort von Azure DevOps bleibt alles stehen.
    assert sync.run() == []
    close(azure, 234567)
    azure.fail = "read"
    assert sync.run() == []
    assert w.tasks.get(second).items_done == 1


def test_the_follow_up_task_does_not_inherit_ticket_items(world) -> None:
    from datetime import timedelta

    from infraportal.tasks.recurrence import RECUR_WEEKLY

    client, w = world
    today = utc_now().date()
    task = add_task(
        w,
        "Bänder wechseln",
        assignee_id=w.ids["anna"],
        due_on=today + timedelta(days=1),
        recurrence=RECUR_WEEKLY,
    )
    token = as_user(client, "anna")
    w.tasks.add_item(task, "Raum aufschließen", now=utc_now())
    note(client, token, task, 123456, checklist="1")
    successor = w.tasks.set_status(
        w.tasks.get(task), STATUS_DONE, "", actor="anna", now=utc_now(), today=today
    )
    assert successor is not None
    assert items(w, successor) == [("Raum aufschließen", False, None)]
