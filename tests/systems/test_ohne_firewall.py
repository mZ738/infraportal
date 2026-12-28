"""Serverformular und Sammelbearbeitung in Server / Systeme ohne die Anwendung Firewall.

Die Stammdaten der Server liegen in den Tabellen des Firewall-Managements; Formular und
Sammelbearbeitung gibt es trotzdem, wenn dessen Oberfläche ausgeschaltet ist.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from infraportal.config import FIREWALL_APP, Settings

from ..conftest import login, make_client
from .conftest import AUTH, REPORT, report
from .test_mandanten import FQDN, OTHER, database_path, post_form
from .test_sammelbearbeitung import ids_by_name, post


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    apps = tuple(app for app in settings.enabled_apps if app != FIREWALL_APP)
    assert apps != settings.enabled_apps
    with make_client(replace(settings, enabled_apps=apps)) as test_client:
        yield test_client


def test_server_form_creates_and_edits_without_the_firewall_app(client: TestClient) -> None:
    login(client)
    assert client.app.state.firewall is None
    assert client.get("/firewall/", follow_redirects=False).status_code == 404
    form = client.get("/systems/servers/new").text
    assert "<h1>Server anlegen</h1>" in form
    assert 'action="/systems/servers/new"' in form
    assert post_form(client, "/systems/servers/new", ip_address="").status_code == 400
    created = post_form(client, "/systems/servers/new", network="192.0.2.0/24", vlan="12")
    assert created.status_code == 303
    assert created.headers["location"].startswith("/systems/systems/1?msg=server_added")
    # Die Seite des Servers zeigt die Angaben aus dem Formular (server_of).
    page = client.get("/systems/systems/1").text
    assert '<h2 id="angaben">Angaben zum Server</h2>' in page
    assert '<span class="muted">VLAN 12</span>' in page
    assert "<dt>Sachgebiet</dt><dd>Betrieb</dd>" in page
    edit = client.get("/systems/systems/1/edit", follow_redirects=False)
    assert edit.headers["location"] == "/systems/servers/1/edit"
    edit_form = client.get("/systems/servers/1/edit").text
    assert 'href="/systems/systems/1"' in edit_form
    saved = post_form(client, "/systems/servers/1/edit", ip_address="192.0.2.11", team="Netz")
    assert saved.status_code == 303
    assert saved.headers["location"].startswith("/systems/systems/1?msg=server_saved")
    assert "<dt>Sachgebiet</dt><dd>Netz</dd>" in client.get("/systems/systems/1").text
    with closing(sqlite3.connect(database_path(client))) as conn:
        assert conn.execute("SELECT name, team, system_id FROM servers").fetchall() == [
            (FQDN, "Netz", 1)
        ]
        assert conn.execute("SELECT ip_address FROM server_addresses").fetchall() == [
            ("192.0.2.11",)
        ]
        actions = [row[0] for row in conn.execute("SELECT action FROM audit_log ORDER BY id")]
    assert [a for a in actions if "Server" in a] == ["Server anlegen", "Server ändern"]


def test_a_reported_system_gets_its_server_without_the_firewall_app(client: TestClient) -> None:
    client.post(REPORT, headers=AUTH, json=report())
    login(client)
    edit = client.get("/systems/systems/1/edit", follow_redirects=False)
    assert edit.headers["location"] == "/systems/servers/new?system=1"
    created = post_form(client, "/systems/servers/new?system=1")
    assert created.status_code == 303
    assert created.headers["location"].startswith("/systems/systems/1?msg=server_added")


def test_bulk_edit_writes_master_data_without_the_firewall_app(client: TestClient) -> None:
    login(client)
    assert post_form(client, "/systems/servers/new", name=OTHER).status_code == 303
    reported = report(name="app07", fqdn="app07.firma.example")
    assert client.post(REPORT, json=reported, headers=AUTH).status_code == 200
    page = client.get("/systems/").text
    assert 'id="bulk"' in page
    # Die Felder der Sammelbearbeitung: Server ohne das Feld der Client-Netze.
    for key in ("team", "environment", "tenants", "applications", "products", "network"):
        assert f'<option value="{key}"' in page
    assert '<option value="owner"' not in page
    chosen = list(ids_by_name(client).values())
    assert len(chosen) == 2
    preview = post(client, chosen, field="products", mode="add", value="Datenbank")
    assert preview.status_code == 200
    assert "ohne Stammdaten" in preview.text
    signature = preview.text.split('name="signature" value="')[1].split('"')[0]
    done = post(
        client,
        chosen,
        field="products",
        mode="add",
        value="Datenbank",
        step="apply",
        signature=signature,
    )
    assert done.status_code == 303
    assert done.headers["location"] == "/systems/?msg=bulk_saved"
    # Netz und VLAN prüft und schreibt dieselbe Logik (check, item, write).
    wrong = post(client, chosen, field="network", mode="set", value="kein Netz")
    assert wrong.status_code == 400
    net = post(client, chosen, field="network", mode="set", value="192.0.2.0/24 VLAN 12")
    assert net.status_code == 200
    signature = net.text.split('name="signature" value="')[1].split('"')[0]
    applied = post(
        client,
        chosen,
        field="network",
        mode="set",
        value="192.0.2.0/24 VLAN 12",
        step="apply",
        signature=signature,
    )
    assert applied.status_code == 303
    with closing(sqlite3.connect(database_path(client))) as conn:
        assert conn.execute("SELECT name, products FROM servers").fetchall() == [
            (OTHER, "Datenbank")
        ]
        assert conn.execute(
            "SELECT ip_address, network, vlan FROM server_addresses"
        ).fetchall() == [("192.0.2.10", "192.0.2.0/24", 12)]
        audit = conn.execute(
            "SELECT target FROM audit_log WHERE action = 'Server / Systeme: Sammeländerung'"
            " ORDER BY id LIMIT 1"
        ).fetchall()
    assert audit == [(f"Produkte hinzufügen: Datenbank (1): {OTHER}; 1 übersprungen",)]
