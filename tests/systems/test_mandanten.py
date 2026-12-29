"""Seit 3.42.0: mehrere Mandanten je Server (mehrere Mandanten je Server).

Gespeichert in ``servers.tenants`` (seit 3.37.0 für Client-Netze), gepflegt nur im Formular des
Servers; Abfragen und Meldungen überschreiben sie nie.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing

from fastapi.testclient import TestClient

from ..conftest import csrf_from, login
from .conftest import AUTH, READ_AUTH, REPORT, add_firewall_rules, report

FQDN = "web01.firma.example"
OTHER = "db01.firma.example"


def post_form(client: TestClient, path: str, **fields: str):
    page = client.get(path)
    data = {
        "name": FQDN,
        "ip_address": "192.0.2.10",
        "team": "Betrieb",
        "csrf_token": csrf_from(page.text),
    }
    data.update(fields)
    return client.post(path, data=data, follow_redirects=False)


def database_path(client: TestClient) -> str:
    return client.app.state.systems.state.repository._db.path


def test_tenants_are_entered_shown_filtered_and_exported(client: TestClient) -> None:
    login(client)
    form = client.get("/systems/servers/new").text
    assert 'name="tenants"' in form
    assert 'id="field-tenants"' in form
    assert "data-multi" in form[form.index('id="field-tenants"') :][:400]
    created = post_form(client, "/systems/servers/new", tenants="Mandant A, Mandant B")
    assert created.status_code == 303
    other = post_form(client, "/systems/servers/new", name=OTHER, ip_address="192.0.2.20")
    assert other.status_code == 303

    page = client.get("/systems/").text
    assert '<th class="hide-lt-1450">Mandanten</th>' in page
    assert '<td data-label="Mandanten" class="hide-lt-1450">Mandant A, Mandant B</td>' in page
    assert '<option value="Mandant A">Mandant A</option>' in page
    assert 'data-filter-fields="q tenant mine band"' in page

    only_a = client.get("/systems/", params={"tenant": "mandant a"}).text
    assert FQDN in only_a
    assert OTHER not in only_a
    assert '<option value="Mandant A" selected>' in only_a
    none = client.get("/systems/", params={"tenant": "Mandant C"}).text
    assert "Keine Treffer für die Suche." in none

    detail = client.get("/systems/systems/1").text
    assert "<dt>Mandanten</dt><dd>Mandant A, Mandant B</dd>" in detail

    export = client.get("/systems/systems.csv", params={"tenant": "Mandant B"})
    header, *rows = export.content.decode("utf-8-sig").splitlines()
    ending = ";Hinweise;Mandanten;Verantwortlich;Vertretung;Reifegrad (%);Stufe"
    assert header.endswith(ending)
    assert len(rows) == 1
    assert rows[0].startswith(FQDN)
    assert ";Mandant A, Mandant B;;;" in rows[0]

    # Dieselbe Spalte wie bei Client-Netzen: Das Firewall-Management filtert damit ebenfalls.
    add_firewall_rules(client)
    firewall = client.get("/firewall/", params={"tenant": "Mandant A"}).text
    assert FQDN in firewall
    assert OTHER not in firewall

    # Die Vorschlagsliste Mandant kennt die verwendeten Werte (gemeinsame Liste).
    again = client.get("/systems/servers/new").text
    assert '<option value="Mandant A"></option>' in again


def test_edit_keeps_and_changes_tenants_and_writes_the_audit_log(client: TestClient) -> None:
    login(client)
    post_form(client, "/systems/servers/new", tenants="Mandant A")
    form = client.get("/systems/servers/1/edit").text
    assert 'name="tenants" value="Mandant A"' in form
    saved = post_form(client, "/systems/servers/1/edit", tenants="Mandant B; mandant b, Mandant C")
    assert saved.status_code == 303
    detail = client.get("/systems/systems/1").text
    assert "<dt>Mandanten</dt><dd>" in detail
    assert "Mandant A" not in detail[detail.index("<dt>Mandanten</dt>") :][:120]
    with closing(sqlite3.connect(database_path(client))) as conn:
        stored = conn.execute("SELECT tenants FROM servers WHERE id = 1").fetchone()[0]
        actions = [row[0] for row in conn.execute("SELECT action FROM audit_log")]
    assert "Mandant A" not in stored
    assert "Mandant C" in stored
    assert "Server ändern" in actions
    # Leeres Feld entfernt die Mandanten.
    post_form(client, "/systems/servers/1/edit", tenants="")
    assert "<dt>Mandanten</dt><dd>—</dd>" in client.get("/systems/systems/1").text


def test_reports_never_overwrite_tenants_and_the_api_reads_them(client: TestClient) -> None:
    login(client)
    post_form(client, "/systems/servers/new", tenants="Mandant A, Mandant B")
    assert client.post(REPORT, headers=AUTH, json=report()).status_code == 200
    assert client.post(REPORT, headers=AUTH, json=report()).status_code == 200
    detail = client.get("/systems/systems/1").text
    assert "<dt>Mandanten</dt><dd>Mandant A, Mandant B</dd>" in detail
    items = client.get("/api/v1/systems", headers=READ_AUTH).json()
    assert [item["tenants"] for item in items if item["name"] == FQDN] == [
        ["Mandant A", "Mandant B"]
    ]


def test_too_long_tenant_names_are_refused_at_the_field(client: TestClient) -> None:
    login(client)
    refused = post_form(client, "/systems/servers/new", tenants="x" * 300)
    assert refused.status_code == 400
    assert 'id="field-tenants-error"' in refused.text
