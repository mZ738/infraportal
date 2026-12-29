"""„Angelegt“ zeigt Status und Zuweisung, wie Azure DevOps sie gerade führt."""

from __future__ import annotations

from fastapi.testclient import TestClient

from infraportal.config import Settings
from infraportal.repository import ROLE_USER, ROLE_VIEWER

from .test_eigene_angelegt import create
from .test_tickets import (  # noqa: F401 - Fixtures
    FakeAzure,
    as_user,
    azure,
    client,
    item,
    settings,
)

ORDERS = "/tickets/orders"
STATUS = '<td data-label="Status">'
ASSIGNED = '<td data-label="Zugewiesen an">'


def test_state_and_assignee_come_from_azure_devops(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
    azure: FakeAzure,  # noqa: F811
) -> None:
    token = as_user(client, settings, "erika", ROLE_USER)
    for title in ("Eins", "Zwei", "Drei"):
        create(client, token, title)
    azure.items[5001] = item(5001, "Aufgabe", "Eins")
    azure.items[5002] = item(5002, "Aufgabe", "Zwei")
    azure.items[5002]["fields"].pop("System.AssignedTo", None)  # type: ignore[union-attr]
    azure.asked.clear()
    page = client.get(ORDERS).text
    # Neueste zuerst; 5003 liefert Azure DevOps nicht.
    assert [part.split("</td>")[0] for part in page.split(STATUS)[1:]] == ["—", "Active", "Active"]
    assert [part.split("</td>")[0] for part in page.split(ASSIGNED)[1:]] == [
        "—",
        "niemand",
        "Erika Beispiel",
    ]
    assert "nicht lesbar" not in page
    # Eine Anfrage für alle, und beim zweiten Öffnen keine.
    client.get(ORDERS)
    assert azure.asked == [[5001, 5002, 5003]]


def test_the_page_works_without_azure_devops(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
    azure: FakeAzure,  # noqa: F811
) -> None:
    create(client, as_user(client, settings, "erika", ROLE_USER), "Eins")
    azure.fail = "read"
    answer = client.get(ORDERS)
    assert answer.status_code == 200
    assert "Der Status ist gerade nicht lesbar" in answer.text
    assert "#5001</a> Eins" in answer.text
    assert STATUS not in answer.text
    assert ASSIGNED in answer.text


def test_without_orders_nothing_is_asked(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
    azure: FakeAzure,  # noqa: F811
) -> None:
    as_user(client, settings, "liest", ROLE_VIEWER, pat=False)
    azure.asked.clear()
    assert "Noch keine Aufgabe angelegt." in client.get(ORDERS).text
    assert azure.asked == []
