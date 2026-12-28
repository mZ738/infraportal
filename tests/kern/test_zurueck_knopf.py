"""Zurück-Knopf links in der Kopfzeile (seit 3.5.0). Seit 3.5.1 führt back.js zur vorher
geöffneten Seite; die Adresse des Knopfs (eine Ebene höher) ist der Weg ohne Skript."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from ..conftest import login

TO_PORTAL = '<a class="button back" href="/" aria-label="Zurück zum Portal">'
TO_START = '<a class="button back" href="/" aria-label="Zurück zur Startseite">'


def to_app(prefix: str) -> str:
    return f'<a class="button back" href="{prefix}/" aria-label="Zurück zu '


@pytest.mark.parametrize(
    "prefix", ["/certmanager", "/firewall", "/adperm", "/systems", "/software", "/monitoring"]
)
def test_app_start_page_leads_back_to_the_portal(client: TestClient, prefix: str) -> None:
    assert login(client).status_code == 303
    page = client.get(f"{prefix}/").text
    assert TO_PORTAL in page
    assert to_app(prefix) not in page


@pytest.mark.parametrize(
    "path",
    [
        "/adperm/orders",
        "/systems/patches",
        "/systems/software",
        "/software/updates",
        "/monitoring/silences",
        "/monitoring/acknowledged",
    ],
)
def test_sub_page_leads_back_to_its_app(client: TestClient, path: str) -> None:
    assert login(client).status_code == 303
    answer = client.get(path)
    assert answer.status_code == 200, path
    prefix = "/" + path.split("/")[1]
    assert to_app(prefix) in answer.text
    assert TO_PORTAL not in answer.text


def test_error_page_of_an_app_leads_back_to_the_app(client: TestClient) -> None:
    assert login(client).status_code == 303
    answer = client.get("/systems/systems/999999")
    assert answer.status_code == 404
    assert to_app("/systems") in answer.text


def test_portal_pages_lead_back_to_the_start_page(client: TestClient) -> None:
    assert 'class="button back"' not in client.get("/login").text
    assert login(client).status_code == 303
    assert 'class="button back"' not in client.get("/").text
    for path in ("/account", "/info", "/admin/users", "/admin/sessions", "/admin/audit", "/api"):
        answer = client.get(path)
        assert answer.status_code == 200, path
        assert TO_START in answer.text, path


def test_back_script_is_loaded_on_app_and_portal_pages(client: TestClient) -> None:
    assert login(client).status_code == 303
    for path in ("/systems/", "/adperm/orders", "/account"):
        assert "/-/static/back.js" in client.get(path).text, path
    script = client.get("/-/static/back.js")
    assert script.status_code == 200
    assert "history.back()" in script.text
    # Nur innerhalb des Portals: Eine fremde vorherige Seite ist kein Ziel.
    assert "location.origin" in script.text
