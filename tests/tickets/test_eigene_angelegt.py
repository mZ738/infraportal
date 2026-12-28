"""Seit 4.7.0: Die Seite „Angelegt“ zeigt jedem die selbst angelegten Tickets, Admins alle.

Gilt für die Seite, die Bestätigung nach dem Anlegen (die Nummer
des Eintrags steht in der Adresse) und die Suche über alle Anwendungen. Der Abschnitt „Tickets“
an einer Aufgabe bleibt, wie er war (tests/tasks/test_ticket_aus_aufgabe.py).
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from infraportal.config import Settings
from infraportal.db import Database
from infraportal.repository import ROLE_USER
from infraportal.tickets.repository import TicketRepository

from ..conftest import TEST_PASSWORD, csrf_from, login, name_person
from .test_special import azure as azure
from .test_special import client as client
from .test_special import settings as settings
from .test_tickets import CHAIN_ALPHA, OTHER, as_user, task

HINT = "Du siehst die Tickets, die du selbst angelegt hast."


def sign_in(client: TestClient, name: str, password: str = OTHER) -> str:
    client.cookies.clear()
    assert login(client, name, password).status_code == 303
    return csrf_from(client.get("/account").text)


def create(client: TestClient, token: str, title: str) -> str:
    answer = client.post("/tickets/create", data=task(token, title=title), follow_redirects=False)
    assert answer.status_code == 303
    return answer.headers["location"]


def two_users(client: TestClient, settings: Settings) -> tuple[str, str]:
    """erika legt „Ticket von Erika“ an, max „Ticket von Max“; zurück: beide Bestätigungen."""
    erika = create(client, as_user(client, settings, "erika", ROLE_USER), "Ticket von Erika")
    client.cookies.clear()
    hans = create(client, as_user(client, settings, "max", ROLE_USER), "Ticket von Max")
    return erika, hans


def test_everyone_sees_only_the_own_orders_and_admins_all(
    client: TestClient, settings: Settings
) -> None:
    two_users(client, settings)
    page = client.get("/tickets/orders").text
    assert "Ticket von Max" in page
    assert "Ticket von Erika" not in page
    assert HINT in page
    # Die Spalte „Angelegt von“ entfällt: Es sind nur die eigenen.
    assert "Angelegt von" not in page

    sign_in(client, "erika")
    page = client.get("/tickets/orders").text
    assert "Ticket von Erika" in page
    assert "Ticket von Max" not in page
    assert HINT in page

    sign_in(client, "admin", TEST_PASSWORD)
    page = client.get("/tickets/orders").text
    assert "Ticket von Erika" in page
    assert "Ticket von Max" in page
    assert HINT not in page
    assert "<th>Angelegt von</th>" in page
    assert '<td data-label="Angelegt von">erika</td>' in page
    assert '<td data-label="Angelegt von">max</td>' in page
    shown = name_person(settings.database_path, "max", "Muster, Max")
    assert f'<td data-label="Angelegt von">{shown}</td>' in client.get("/tickets/orders").text


def test_without_own_orders_the_page_is_empty(client: TestClient, settings: Settings) -> None:
    two_users(client, settings)
    client.cookies.clear()
    as_user(client, settings, "neu", ROLE_USER)
    page = client.get("/tickets/orders").text
    assert "Noch keine Aufgabe angelegt." in page
    assert HINT in page
    assert "Ticket von" not in page


def test_confirmation_shows_only_the_own_order(client: TestClient, settings: Settings) -> None:
    erika, hans = two_users(client, settings)
    assert erika.endswith("created=1")
    assert hans.endswith("created=2")
    # max ist angemeldet: die eigene Bestätigung ja, die fremde Nummer wie eine unbekannte.
    assert "Ticket von Max</a> ist angelegt" in client.get(hans).text
    foreign = client.get(erika)
    assert foreign.status_code == 200
    assert "ist angelegt" not in foreign.text
    assert "Ticket von Erika" not in foreign.text
    special = client.get("/tickets/special", params={"created": "1,2", "story": "111"}).text
    assert "Ticket von Max" in special
    assert "Ticket von Erika" not in special
    assert "1 Aufgabe unter #111 angelegt" in special

    sign_in(client, "admin", TEST_PASSWORD)
    assert "Ticket von Erika</a> ist angelegt" in client.get(erika).text


def test_story_tasks_belong_to_who_created_them(client: TestClient, settings: Settings) -> None:
    token = as_user(client, settings, "erika", ROLE_USER)
    answer = client.post("/tickets/special/story", data={"csrf_token": token, "story": "111"})
    assert "2 Aufgaben unter #111 angelegt" in answer.text
    assert client.get("/tickets/orders").text.count('data-label="Aufgabe"') == 2
    client.cookies.clear()
    as_user(client, settings, "max", ROLE_USER)
    assert "Noch keine Aufgabe angelegt." in client.get("/tickets/orders").text
    assert "angelegt:" not in client.get("/tickets/special", params={"created": "1,2,3"}).text


def test_search_finds_only_the_own_orders(client: TestClient, settings: Settings) -> None:
    two_users(client, settings)
    page = client.get("/search", params={"q": "Ticket von"}).text
    assert "Ticket von Max" in page
    assert "Ticket von Erika" not in page
    assert "Kein Treffer" in client.get("/search", params={"q": "Erika"}).text

    sign_in(client, "erika")
    page = client.get("/search", params={"q": "Ticket von"}).text
    assert "Ticket von Erika" in page
    assert "Ticket von Max" not in page

    sign_in(client, "admin", TEST_PASSWORD)
    page = client.get("/search", params={"q": "Ticket von"}).text
    assert "Ticket von Erika" in page
    assert "Ticket von Max" in page


def test_names_compare_without_case_and_nameless_rows_are_for_admins(
    client: TestClient, settings: Settings
) -> None:
    as_user(client, settings, "erika", ROLE_USER)
    repository = TicketRepository(Database(settings.database_path))
    common = {
        "project": "Alpha",
        "parent_id": int(CHAIN_ALPHA["l2"]),
        "path": "Epic",
        "tenants": (),
        "assigned_to": "",
    }
    own = repository.record(username="ERIKA", work_item_id=7001, title="Gross", **common)
    nameless = repository.record(username="", work_item_id=7002, title="Ohne Namen", **common)
    other = repository.record(username="erikas", work_item_id=7003, title="Fast", **common)

    assert [order.id for order in repository.orders(owner="erika")] == [own]
    assert [order.id for order in repository.orders(owner="")] == [nameless]
    assert [order.id for order in repository.orders()] == [other, nameless, own]
    assert repository.order(own, owner="Erika") is not None
    assert repository.order(nameless, owner="erika") is None
    assert repository.order(other, owner="erika") is None
    assert repository.order(other) is not None
    # LIKE-Zeichen im Namen sind Text.
    assert repository.orders(owner="erik_") == []
    assert repository.orders(owner="%") == []

    page = client.get("/tickets/orders").text
    assert "Gross" in page
    assert "Ohne Namen" not in page
    assert "Fast" not in page
    sign_in(client, "admin", TEST_PASSWORD)
    page = client.get("/tickets/orders").text
    assert "Ohne Namen" in page
    assert "Fast" in page
