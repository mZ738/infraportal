"""Angleichung der Anwendungen (1.41.0), Schritt 1: Rechte, Änderungsprotokoll, schnelle Fehler.

„Rolle je App überall“ und „Fachliche Einträge überall“.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.audit import AuditLog
from infraportal.config import KNOWN_APPS, Settings
from infraportal.db import Database, utc_now
from infraportal.repository import ROLE_USER, Repository
from infraportal.runtime_settings import DEFINITIONS
from infraportal.software.repository import SoftwareRepository
from infraportal.systems.report_parse import parse_report
from infraportal.systems.repositories import SystemRepository
from infraportal.web import create_app

from ..conftest import base_env, csrf_from, load_settings_api, login

OTHER = "ein-zweites-langes-passwort"
NOW = datetime(2026, 11, 15, 12, 0, tzinfo=UTC)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return load_settings_api(base_env(tmp_path))


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    app = create_app(settings, start_scheduler=False)
    with TestClient(app, base_url="https://portal.example.test") as test_client:
        yield test_client


def actions(settings: Settings, actor: str) -> list[tuple[str, str]]:
    log = AuditLog(Database(settings.database_path))
    return [(e.action, e.target) for e in log.entries(actor=actor)]


def add_system(settings: Settings, name: str = "app01.firma.example") -> None:
    database = Database(settings.database_path)
    database.migrate()
    SystemRepository(database).store_report(
        parse_report(
            {
                "name": name,
                "fqdn": name,
                "os": {"family": "windows", "name": "Windows Server 2025"},
                "addresses": [],
                "software": [],
            }
        ),
        now=NOW,
        history_days=365,
    )


# --- Rolle je Anwendung ------------------------------------------------------------------


def test_user_role_writes_in_systems(client: TestClient, settings: Settings) -> None:
    add_system(settings)
    Repository(Database(settings.database_path)).create_user(
        "nutzer", OTHER, ROLE_USER, apps=["systems"]
    )
    login(client, "nutzer", OTHER)
    detail = client.get("/systems/systems/1").text
    assert "/systems/systems/1/rename" in detail
    # Seit 3.51.0 steht die Inventarisierung im Dialog „Bearbeiten“; der alte Weg bleibt.
    assert "/systems/systems/1/edit" in detail
    done = client.post(
        "/systems/systems/1/inventory",
        data={"csrf_token": csrf_from(detail), "inventory": "none"},
        follow_redirects=False,
    )
    assert done.status_code == 303
    assert client.get("/systems/systems/1/delete").status_code == 200
    assert ("Inventarisierung ändern", "app01.firma.example: none") in actions(settings, "nutzer")
    # Kein zweiter Eintrag mit Methode und Pfad für dieselbe Aktion.
    assert not any(a.startswith("POST /systems/") for a, _ in actions(settings, "nutzer"))


def test_user_role_writes_in_software(client: TestClient, settings: Settings, tmp_path) -> None:
    database = Database(settings.database_path)
    database.migrate()
    folder = tmp_path / "leer"
    folder.mkdir()
    Repository(database).create_user("nutzer", OTHER, ROLE_USER, apps=["software"])
    # Seit 2.8.0 legt ein Admin das Produkt an (der Ordner bestimmt, wo sich das Lesekonto
    # anmeldet); alles Weitere schreibt die Rolle „Benutzer“.
    SoftwareRepository(database).add_product("Leer", str(folder), now=utc_now())
    login(client, "nutzer", OTHER)
    assert client.get("/software/products/new").status_code == 403
    form = client.get("/software/products/1/edit")
    assert form.status_code == 200
    done = client.post(
        "/software/products/1/edit",
        data={
            "name": "Umbenannt",
            "folder": str(folder),
            "team": "Betrieb",
            "csrf_token": csrf_from(form.text),
        },
        follow_redirects=False,
    )
    assert done.status_code == 303
    assert [p.name for p in SoftwareRepository(database).list_products()] == ["Umbenannt"]
    assert 'href="/software/products/1/delete"' in client.get("/software/products/1").text
    logged = actions(settings, "nutzer")
    assert any(a == "Software-Produkt bearbeiten" for a, _ in logged)
    assert not any(a.startswith("POST /software/") for a, _ in logged)


# --- Fachliche Einträge im Änderungsprotokoll --------------------------------------------


def test_firewall_actions_are_logged_by_name(client: TestClient, settings: Settings) -> None:
    login(client)
    form = client.get("/systems/servers/new?back=firewall")
    done = client.post(
        "/systems/servers/new?back=firewall",
        data={
            "name": "web01.firma.example",
            "ip_address": "192.0.2.10",
            "network": "",
            "vlan": "",
            "products": "",
            "applications": "",
            "team": "Betrieb",
            "description": "",
            "csrf_token": csrf_from(form.text),
        },
        follow_redirects=False,
    )
    assert done.status_code == 303
    confirm = client.get("/firewall/servers/1/delete")
    client.post("/firewall/servers/1/delete", data={"csrf_token": csrf_from(confirm.text)})
    logged = actions(settings, "admin")
    assert ("Server anlegen", "web01.firma.example") in logged
    assert ("Server löschen", "web01.firma.example mit 0 Regel(n)") in logged
    assert not any(a.startswith("POST /firewall/servers") for a, _ in logged)


def test_failed_write_keeps_method_and_path(client: TestClient, settings: Settings) -> None:
    login(client)
    form = client.get("/systems/servers/new?back=firewall")
    bad = client.post(
        "/systems/servers/new?back=firewall", data={"name": "", "csrf_token": csrf_from(form.text)}
    )
    assert bad.status_code == 400
    log = AuditLog(Database(settings.database_path)).entries(actor="admin")
    entry = next(e for e in log if e.action == "POST /systems/servers/new")
    assert entry.outcome == "HTTP 400"


# --- Schnelle Korrekturen ----------------------------------------------------------------


@pytest.mark.parametrize("app_id", [app.id for app in KNOWN_APPS])
def test_every_app_allows_fetch_to_itself(client: TestClient, app_id: str) -> None:
    """Der Sofortfilter (filters.js) ruft fetch() auf; ohne connect-src greift default-src."""
    login(client)
    policy = client.get(f"/{app_id}/").headers["content-security-policy"]
    assert "default-src 'none'" in policy
    if app_id in ("certmanager", "firewall", "adperm"):
        assert "connect-src 'self'" in policy


def test_dns_suffixes_belong_to_the_portal_tab() -> None:
    definition = next(d for d in DEFINITIONS if d.key == "DNS_SEARCH_SUFFIXES")
    assert definition.app is None


# --- API je Anwendung (1.44.0) ---------------------------------------------------------


def test_software_and_firewall_have_read_endpoints(tmp_path: Path) -> None:
    token = "r" * 40
    settings = load_settings_api({**base_env(tmp_path), "API_READ_TOKEN": token})
    app = create_app(settings, start_scheduler=False)
    auth = {"Authorization": f"Bearer {token}"}
    with TestClient(app, base_url="https://portal.example.test") as api:
        folder = tmp_path / "leer"
        folder.mkdir()
        database = Database(settings.database_path)
        SoftwareRepository(database).add_product("Leer", str(folder), now=NOW)
        assert api.get("/api/v1/software/products").status_code == 401
        products = api.get("/api/v1/software/products", headers=auth)
        assert products.status_code == 200
        assert products.json()[0]["name"] == "Leer"
        assert products.json()[0]["assigned"] is False
        assert api.get("/api/v1/software/updates", headers=auth).json() == []
        login(api)
        form = api.get("/systems/servers/new?back=firewall")
        api.post(
            "/systems/servers/new?back=firewall",
            data={
                "name": "web01.firma.example",
                "ip_address": "192.0.2.10",
                "network": "",
                "vlan": "",
                "products": "",
                "applications": "",
                "team": "Betrieb",
                "description": "",
                "csrf_token": csrf_from(form.text),
            },
        )
        servers = api.get("/api/v1/firewall/servers", headers=auth).json()
        assert servers[0]["name"] == "web01.firma.example"
        assert servers[0]["addresses"] == ["192.0.2.10"]
        assert servers[0]["rules"] == 0
        listed = api.get("/api?tab=monitoring").text
        for path in ("/software/products", "/software/updates", "/firewall/servers"):
            assert path in listed
