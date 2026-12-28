"""Seit 2.5.0: Server anlegen und bearbeiten in Server / Systeme (firewall/web/serverform.py)."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from dataclasses import replace

from fastapi.testclient import TestClient

from infraportal.config import CERTIFICATES_APP, FIREWALL_APP, Settings
from infraportal.db import _MIGRATIONS, Database, _split_statements
from infraportal.systems.repositories import SystemRepository

from ..conftest import csrf_from, login, make_client
from .conftest import AUTH, REPORT, report

FQDN = "web01.firma.example"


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


def test_server_is_created_and_edited_in_server_systeme(client: TestClient) -> None:
    login(client)
    overview = client.get("/systems/").text
    assert 'href="/systems/servers/new">Server anlegen</a>' in overview
    form = client.get("/systems/servers/new").text
    assert "<h1>Server anlegen</h1>" in form
    assert 'action="/systems/servers/new"' in form
    assert "/-/static/address-rows.js" in form
    assert 'class="stack server-form"' in form
    missing_ip = post_form(client, "/systems/servers/new", ip_address="")
    assert missing_ip.status_code == 400
    created = post_form(client, "/systems/servers/new", team="Betrieb")
    assert created.status_code == 303
    assert created.headers["location"].startswith("/systems/systems/1?msg=server_added")
    page = client.get("/systems/systems/1?msg=server_added").text
    assert "Server wurde angelegt." in page
    assert 'href="/systems/systems/1/edit">Bearbeiten</a>' in page
    # Bearbeiten führt zum Formular des Servers im Firewall-Management.
    edit = client.get("/systems/systems/1/edit", follow_redirects=False)
    assert edit.headers["location"] == "/systems/servers/1/edit"
    saved = post_form(client, "/systems/servers/1/edit", ip_address="192.0.2.11")
    assert saved.headers["location"].startswith("/systems/systems/1?msg=server_saved")
    assert "192.0.2.11" in client.get("/firewall/servers/1").text


def test_a_system_without_server_gets_one_and_keeps_its_number(client: TestClient) -> None:
    client.post(REPORT, headers=AUTH, json=report())
    login(client)
    edit = client.get("/systems/systems/1/edit", follow_redirects=False)
    assert edit.headers["location"] == "/systems/servers/new?system=1"
    form = client.get("/systems/servers/new?system=1").text
    assert f'name="name" value="{FQDN}"' in form
    assert '<input type="hidden" name="system" value="1">' in form
    # Ein geänderter Name benennt das System um, statt ein zweites anzulegen.
    created = post_form(
        client, "/systems/servers/new?system=1", name="web02.firma.example", system="1"
    )
    assert created.headers["location"].startswith("/systems/systems/1?msg=server_added")
    systems = SystemRepository(Database(client.app.state.systems.state.repository._db.path))
    assert [s.name for s in systems.list_systems()] == ["web02.firma.example"]
    assert systems.system_server_id(1) == 1


def test_firewall_buttons_lead_to_server_systeme_and_back(client: TestClient) -> None:
    login(client)
    new = client.get("/firewall/servers/new", follow_redirects=False)
    assert (new.status_code, new.headers["location"]) == (303, "/systems/servers/new?back=firewall")
    form = client.get("/systems/servers/new?back=firewall").text
    assert '<input type="hidden" name="back" value="firewall">' in form
    assert 'href="/firewall/">← Zurück</a>' in form
    created = post_form(client, "/systems/servers/new?back=firewall", back="firewall")
    assert created.headers["location"].startswith("/firewall/servers/1?msg=server_added")
    edit = client.get("/firewall/servers/1/edit", follow_redirects=False)
    assert edit.headers["location"] == "/systems/servers/1/edit?back=firewall"
    assert client.get("/firewall/servers/99/edit", follow_redirects=False).status_code == 404
    # Ein POST an die alte Adresse kommt mit Methode und Formular an (307).
    old = client.post("/firewall/servers/new", data={}, follow_redirects=False)
    assert (old.status_code, old.headers["location"]) == (
        307,
        "/systems/servers/new?back=firewall",
    )


def test_from_a_certificate_the_form_says_where_to_go_back(client: TestClient) -> None:
    login(client)
    form = client.get("/systems/servers/new?back=certificates").text
    assert "Das Zertifikat ist im anderen Tab noch offen." in form
    created = post_form(client, "/systems/servers/new?back=certificates", back="certificates")
    assert created.headers["location"].startswith("/systems/systems/1?msg=server_added_tab")
    assert "dieser Tab kann zu." in client.get(created.headers["location"]).text
    certificate_form = client.get("/certmanager/certificates/new").text
    assert "Server anlegen" not in certificate_form  # erst im Prüfdialog mit den Feldern


def test_without_server_systeme_the_firewall_keeps_the_form(settings: Settings) -> None:
    with make_client(replace(settings, enabled_apps=(FIREWALL_APP, CERTIFICATES_APP))) as client:
        assert login(client).status_code == 303
        form = client.get("/firewall/servers/new")
        assert form.status_code == 200
        assert 'action="/firewall/servers/new"' in form.text
        created = post_form(client, "/firewall/servers/new")
        assert created.headers["location"].startswith("/firewall/servers/1?msg=server_added")
        assert "/systems/" not in client.get("/suggestions?field=system").text


def test_suggestion_list_of_servers_only_shows_them(client: TestClient) -> None:
    login(client)
    post_form(client, "/systems/servers/new")
    page = client.get("/suggestions?field=system").text
    assert FQDN in page
    assert 'href="/systems/">Server / Systeme</a>' in page
    token = csrf_from(page)
    for action in ("add", "rename", "delete"):
        refused = client.post(
            f"/suggestions/system/{action}",
            data={"csrf_token": token, "values": "neu.firma.example", "old": FQDN, "new": "x"},
        )
        assert refused.status_code == 400
    assert [
        s.name
        for s in SystemRepository(client.app.state.systems.state.repository._db).list_systems()
    ] == [FQDN]


def test_server_list_shows_50_per_page(client: TestClient) -> None:
    for number in range(51):
        client.post(
            REPORT,
            headers=AUTH,
            json=report(name=f"s{number:02d}", fqdn=f"s{number:02d}.firma.example"),
        )
    login(client)
    first = client.get("/systems/").text
    assert first.count('<td data-label="Server"><a ') == 50
    assert "s49.firma.example" in first
    second = client.get("/systems/?page=2").text
    assert second.count('<td data-label="Server"><a ') == 1


def test_update_gives_writers_in_firewall_or_certificates_the_systems_role(tmp_path) -> None:
    path = tmp_path / "portal.sqlite3"
    with closing(sqlite3.connect(path)) as conn, conn:
        for script in _MIGRATIONS[:27]:
            for statement in _split_statements(script):
                conn.execute(statement)
        conn.execute("PRAGMA user_version = 27")
        conn.execute(
            "INSERT INTO users (id, username, password_hash, created_at, role) VALUES"
            " (1, 'chef', 'x', '2026-01-01T00:00:00Z', 'admin'),"
            " (2, 'fw', 'x', '2026-01-01T00:00:00Z', 'user'),"
            " (3, 'cert', 'x', '2026-01-01T00:00:00Z', 'user'),"
            " (4, 'leser', 'x', '2026-01-01T00:00:00Z', 'viewer'),"
            " (5, 'schon', 'x', '2026-01-01T00:00:00Z', 'user')"
        )
        conn.execute("DELETE FROM user_app_roles")
        conn.executemany(
            "INSERT INTO user_app_roles (user_id, app, role) VALUES (?, ?, ?)",
            [
                (2, "firewall", "user"),
                (3, "certmanager", "user"),
                (3, "systems", "viewer"),
                (4, "firewall", "viewer"),
                (5, "firewall", "user"),
                (5, "systems", "user"),
            ],
        )
    Database(path).migrate()
    with closing(sqlite3.connect(path)) as conn:
        roles = conn.execute(
            "SELECT user_id, role FROM user_app_roles WHERE app = 'systems' ORDER BY user_id"
        ).fetchall()
        # Nur die Einträge dieses Updates; Schema 53 (3.30.0, Berichte) schreibt eigene.
        entries = conn.execute(
            "SELECT actor, action, target FROM audit_log WHERE target LIKE '%Update auf 2.5.0%'"
            " ORDER BY id"
        ).fetchall()
    assert roles == [(2, "user"), (3, "user"), (5, "user")]
    assert [target.split(":")[0] for _, _, target in entries] == ["fw", "cert"]
    assert entries[0][:2] == ("System", "Rolle in Anwendung ändern")


# --- 2.6.0 ----------------------------------------------------------------------------------


def test_editing_a_reported_server_prefills_its_addresses_and_says_edit(client: TestClient) -> None:
    client.post(REPORT, headers=AUTH, json=report())
    login(client)
    form = client.get("/systems/systems/1/edit")
    assert form.url.path == "/systems/servers/new"
    page = form.text
    assert "<h1>Server bearbeiten</h1>" in page
    assert f"<title>{FQDN} bearbeiten" in page
    assert ">Speichern</button>" in page
    assert "Server anlegen</h1>" not in page
    # Adressen aus der letzten Meldung, ohne DNS
    assert 'name="ip_address" value="192.0.2.10"' in page
    assert 'name="network" value="192.0.2.0/24"' in page
    assert 'name="addr-0-ip_address" value="2001:db8:1:2::5"' in page
    assert "laut seiner Meldung" in page
    new = client.get("/systems/servers/new").text
    assert "<h1>Server anlegen</h1>" in new
    assert ">Anlegen</button>" in new


def test_server_list_shows_and_finds_the_products(client: TestClient) -> None:
    login(client)
    post_form(client, "/systems/servers/new", products="Jira, Confluence")
    post_form(client, "/systems/servers/new", name="db01.firma.example", ip_address="192.0.2.20")
    page = client.get("/systems/").text
    assert '<th class="hide-lt-1250">Produkte</th>' in page
    assert '<td data-label="Produkte" class="hide-lt-1250">Jira, Confluence</td>' in page
    assert '<td data-label="Produkte" class="hide-lt-1250">—</td>' in page
    found = client.get("/systems/", params={"q": "confluence"}).text
    assert FQDN in found
    assert "db01.firma.example" not in found
    export = client.get("/systems/systems.csv").content.decode("utf-8-sig")
    header, *rows = export.splitlines()
    assert header.endswith(";Produkte;Umgebung;Hinweise;Mandanten;Verantwortlich;Vertretung")
    assert any(row.startswith(FQDN) and row.endswith(";Jira, Confluence;;;;;") for row in rows)


def test_server_list_and_application_search_filter_while_typing(client: TestClient) -> None:
    login(client)
    page = client.get("/systems/?status=failed").text
    assert 'data-live-filter data-filter-fields="q tenant mine"' in page
    assert '<input type="hidden" name="status" value="failed">' in page
    assert "data-filter-submit>Suchen</button>" in page
    assert "data-filter-reset hidden>Suche zurücksetzen</a>" in page
    assert '<p id="filter-status" class="visually-hidden" role="status"></p>' in page
    # Die Statusknöpfe stehen im getauschten Bereich, damit ihre Zahlen mitlaufen.
    results = page.split('<div id="results">')[1]
    assert "CSV exportieren" in results
    assert "Alle zeigen" in results
    assert "/-/static/filters.js?v=" in page
    search = client.get("/systems/software").text
    assert 'data-live-filter data-filter-fields="q version"' in search
    assert '<div id="results">' in search
    script = client.get("/-/static/filters.js").text
    assert 'target.matches("input[type=search], input[type=text]")' in script


def test_environment_is_a_server_field_with_suggestions(client: TestClient) -> None:
    login(client)
    form = client.get("/systems/servers/new").text
    assert 'id="field-environment" name="environment"' in form
    for value in ("Test", "Entwicklung", "Qualitätssicherung", "Produktion"):
        assert f'<option value="{value}"></option>' in form
    created = post_form(client, "/systems/servers/new", environment="  Produktion ")
    assert created.status_code == 303
    assert "<dt>Umgebung</dt><dd>Produktion</dd>" in client.get("/firewall/servers/1").text
    assert "<dt>Umgebung</dt><dd>Produktion</dd>" in client.get("/systems/systems/1").text
    listed = client.get("/systems/").text
    assert '<td data-label="Umgebung" class="hide-lt-1450">Produktion</td>' in listed
    # Seit 2.6.1 erst ab 1450 Pixel, damit die Liste bei 1300 Pixel ohne Rollbalken passt.
    assert '<th class="hide-lt-1450">Hardware</th>' in listed
    assert '<th class="hide-lt-1450">Letzter Neustart</th>' in listed
    assert FQDN in client.get("/firewall/", params={"q": "produktion", "regeln": "alle"}).text
    edit = client.get("/systems/servers/1/edit").text
    assert 'name="environment" value="Produktion"' in edit
    lists = client.get("/suggestions", params={"field": "environment"}).text
    assert "Umgebung" in lists
    assert "Firewall-Management: 1" + chr(0xD7) in lists  # 1-mal verwendet
    long = post_form(client, "/systems/servers/1/edit", environment="x" * 300)
    assert long.status_code == 400
    assert 'id="field-environment"' in long.text


def test_migration_to_schema_29_adds_the_environment(tmp_path) -> None:
    import sqlite3
    from contextlib import closing

    from infraportal.db import _MIGRATIONS, Database, _split_statements

    path = tmp_path / "portal.sqlite3"
    with closing(sqlite3.connect(path)) as conn, conn:
        for script in _MIGRATIONS[:28]:
            for statement in _split_statements(script):
                conn.execute(statement)
        conn.execute("PRAGMA user_version = 28")
        conn.execute(
            "INSERT INTO servers (id, name, created_at, updated_at)"
            " VALUES (1, 'alt.firma.example', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')"
        )
        conn.execute("INSERT INTO suggestions (field, value) VALUES ('environment', 'produktion')")
    Database(path).migrate()
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("SELECT environment FROM servers").fetchone() == ("",)
        values = [
            row[0]
            for row in conn.execute(
                "SELECT value FROM suggestions WHERE field = 'environment' ORDER BY id"
            )
        ]
    # Vorhandene Einträge bleiben; gleiche in anderer Schreibweise kommen nicht doppelt.
    assert values == ["produktion", "Test", "Entwicklung", "Qualitätssicherung"]


# --- 2.6.3 ----------------------------------------------------------------------------------


def test_entered_data_is_always_visible_also_without_a_report(client: TestClient) -> None:
    login(client)
    post_form(
        client,
        "/systems/servers/new",
        ip_address="192.0.2.10",
        network="192.0.2.0/24",
        vlan="12",
        team="Betrieb",
    )
    page = client.get("/systems/systems/1").text
    assert '<h2 id="angaben">Angaben zum Server</h2>' in page
    assert "192.0.2.10" in page
    assert '<span class="muted">Netz 192.0.2.0/24</span>' in page
    assert '<span class="muted">VLAN 12</span>' in page
    assert "<dt>Sachgebiet</dt><dd>Betrieb</dd>" in page
    # Leere Felder stehen trotzdem da.
    for label in ("Umgebung", "Produkte", "Anwendung"):
        assert f"<dt>{label}</dt><dd>—</dd>" in page
    assert '<dt>Notizen</dt><dd class="notes">—</dd>' in page
    assert '<h2 id="gemeldet">Gemeldete Daten</h2>' in page
    assert "Der Server hat noch nichts gemeldet" in page
    for label in ("Betriebssystem", "Arbeitsspeicher", "Letztes Update"):
        assert f"<dt>{label}</dt><dd>—</dd>" in page
    assert page.split("<dt>Gemeldete Adressen</dt>")[1].split("</dd>")[0].strip() == "<dd>—"
    assert "<dt>Letzte Meldung</dt><dd>noch keine</dd>" in page
    listed = client.get("/systems/").text
    assert '192.0.2.10 <span class="muted small">eingetragen</span>' in listed


def test_reported_and_entered_addresses_stand_side_by_side(client: TestClient) -> None:
    client.post(REPORT, headers=AUTH, json=report())
    login(client)
    page = client.get("/systems/systems/1").text
    assert "Noch nichts eingetragen." in page
    assert page.split("<dt>Eingetragene Adressen</dt>")[1].split("</dd>")[0].strip() == "<dd>—"
    assert "Windows Server 2022 Standard" in page
    assert "Der Server hat noch nichts gemeldet" not in page
    post_form(client, "/systems/servers/new?system=1", ip_address="192.0.2.99", system="1")
    after = client.get("/systems/systems/1").text
    entered = after.split("<dt>Eingetragene Adressen</dt>")[1].split("</dd>")[0]
    reported = after.split("<dt>Gemeldete Adressen</dt>")[1].split("</dd>")[0]
    assert "192.0.2.99" in entered
    assert "192.0.2.10" in reported
    # Mit Meldung zeigt die Liste die gemeldeten Adressen.
    listed = client.get("/systems/").text
    assert "eingetragen</span>" not in listed


def test_team_is_required_in_the_form_also_for_older_servers(client: TestClient) -> None:
    """Seit 3.45.0: Ohne Sachgebiet sähe ein eingeschränkter Benutzer den Server nie."""
    login(client)
    form = client.get("/systems/servers/new").text
    label = form[form.index('<label for="field-team">') :].split("</label>", 1)[0]
    assert "(optional)" not in label
    assert "Bestimmt, wer den Server sieht" in label
    field = form[form.index('id="field-team"') :].split(">", 1)[0]
    assert " required" in field

    refused = post_form(client, "/systems/servers/new", team="  ")
    assert refused.status_code == 400
    assert "Bitte das Sachgebiet angeben." in refused.text
    assert post_form(client, "/systems/servers/new").status_code == 303

    # Bestand ohne Sachgebiet bleibt, bis ihn jemand bearbeitet.
    path = client.app.state.systems.state.repository._db.path
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("UPDATE servers SET team = ''")
    assert client.get("/systems/servers/1/edit").status_code == 200
    kept = post_form(client, "/systems/servers/1/edit", team="")
    assert kept.status_code == 400
    assert "Bitte das Sachgebiet angeben." in kept.text
    assert post_form(client, "/systems/servers/1/edit", team="Betrieb").status_code == 303
