"""Seit 3.55.0: An einer Aufgabe stehen zu jedem Ticket Typ, Status, Mandant und Zuweisung, wie
in der Anwendung Tickets. Das Portal liest sie beim Öffnen aus Azure
DevOps und speichert sie nicht."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import load_settings
from infraportal.suggestions import SuggestionStore
from infraportal.tasklinks import TicketFacts
from infraportal.tickets import facts as facts_module
from infraportal.tickets.facts import TicketFactsCache
from infraportal.web import create_app

from ..conftest import base_env
from ..tickets.test_tickets import BASE, FakeAzure, item
from .helpers import World, add_task, as_user, build_world


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def azure() -> FakeAzure:
    found = FakeAzure()
    found.items[123456] = item(123456, "Fehler", "Drucker im Lager", tags="Mandant B; dringend")
    return found


def test_tags_from_the_tenant_list_count_as_tenant(azure: FakeAzure) -> None:
    read = TicketFactsCache(azure, lambda: ["mandant a", "Mandant B"])
    found = read([900, 123456, 777777])
    person = "Erika Beispiel"
    # Die Schreibweise der Vorschlagsliste gilt, nicht die des Tags.
    assert found == {
        900: TicketFacts(
            "Schon vorhanden", "Aufgabe", "Active", ("mandant a", "Mandant B"), person
        ),
        123456: TicketFacts("Drucker im Lager", "Fehler", "Active", ("Mandant B",), person),
    }
    # Eine Nummer, die Azure DevOps nicht liefert, fehlt einfach.
    assert azure.asked == [[900, 123456, 777777]]


def test_answers_are_kept_two_minutes(azure: FakeAzure) -> None:
    clock = Clock()
    read = TicketFactsCache(azure, list, clock=clock)
    read([900])
    read([900, 900])
    assert azure.asked == [[900]]
    clock.now += facts_module.KEEP_SECONDS
    read([900])
    assert azure.asked == [[900], [900]]


def test_after_a_failure_the_page_does_not_wait_again_for_a_minute(azure: FakeAzure) -> None:
    clock = Clock()
    read = TicketFactsCache(azure, list, clock=clock)
    azure.fail = "read"
    assert read([900]) is None
    azure.fail = ""
    assert read([900]) is None
    assert azure.asked == []
    clock.now += facts_module.PAUSE_SECONDS
    assert set(read([900]) or {}) == {900}


def test_nothing_is_asked_without_valid_numbers(azure: FakeAzure) -> None:
    read = TicketFactsCache(azure, list)
    assert read([]) == {}
    assert read([0, -5, 2**40]) == {}
    assert azure.asked == []


def start(tmp_path: Path, azure: FakeAzure) -> Iterator[tuple[TestClient, World]]:
    settings = load_settings(
        {**base_env(tmp_path), "AZDO_URL": BASE, "AZDO_PAT": "p" * 52, "TICKETS_EPICS": "100"}
    )
    app = create_app(settings, start_scheduler=False, work_items=azure)
    with TestClient(app, base_url="https://portal.example.test") as client:
        w = build_world(settings)
        SuggestionStore(w.database, settings.enabled_apps).add("tenants", ["Mandant B"])
        yield client, w


@pytest.fixture
def world(tmp_path: Path, azure: FakeAzure) -> Iterator[tuple[TestClient, World]]:
    yield from start(tmp_path, azure)


def test_the_task_shows_type_state_tenant_and_assignee(world, azure: FakeAzure) -> None:
    client, w = world
    task_id = add_task(w, "Drucker tauschen", assignee_id=w.ids["anna"])
    token = as_user(client, "anna")
    for number in ("123456", "654321"):
        client.post(
            f"/tasks/{task_id}/tickets",
            data={"csrf_token": token, "number": number},
            follow_redirects=False,
        )
    page = client.get(f"/tasks/{task_id}").text
    assert "<th>Typ</th><th>Status</th><th>Mandant</th><th>Zugewiesen an</th>" in page
    assert '<td data-label="Typ">Fehler</td>' in page
    assert '<td data-label="Status">Active</td>' in page
    assert '<td data-label="Mandant">Mandant B</td>' in page
    assert '<td data-label="Zugewiesen an">Erika Beispiel</td>' in page
    assert '<span class="muted small">Drucker im Lager</span>' in page
    # 654321 liefert Azure DevOps nicht: Striche, keine Fehlermeldung.
    assert page.count('<td data-label="Typ">—</td>') == 1
    assert "gerade nicht lesbar" not in page
    assert azure.asked[-1] == [123456, 654321]


def test_without_azure_devops_answer_the_table_stays_and_says_so(world, azure: FakeAzure) -> None:
    client, w = world
    task_id = add_task(w, "Drucker tauschen", assignee_id=w.ids["anna"])
    token = as_user(client, "anna")
    client.post(
        f"/tasks/{task_id}/tickets",
        data={"csrf_token": token, "number": "123456"},
        follow_redirects=False,
    )
    azure.fail = "read"
    page = client.get(f"/tasks/{task_id}").text
    assert "#123456" in page
    assert "gerade nicht lesbar" in page
    assert '<td data-label="Typ">—</td>' in page


def test_without_tickets_azure_devops_is_not_asked(world, azure: FakeAzure) -> None:
    client, w = world
    task_id = add_task(w, "Ohne Ticket", assignee_id=w.ids["anna"])
    as_user(client, "anna")
    asked = len(azure.asked)
    assert "Noch kein Ticket an dieser Aufgabe." in client.get(f"/tasks/{task_id}").text
    assert len(azure.asked) == asked
