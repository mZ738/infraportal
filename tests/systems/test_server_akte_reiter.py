"""Server-Akte: Reiter mit den Daten anderer Anwendungen zu genau diesem Server.

Schwachstellen, Firewall, Lizenzen und SAP. Ein Reiter erscheint nur, wenn der Benutzer die
Anwendung sehen darf, sie läuft und es etwas zu zeigen gibt; wer auf Sachgebiete eingeschränkt
ist, sieht darin nur, was er auch in der Anwendung selbst sieht.
"""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import Settings
from infraportal.db import Database
from infraportal.licenses.models import CredentialInput, LicenseInput
from infraportal.licenses.repository import LicenseRepository
from infraportal.repository import ROLE_USER, Repository
from infraportal.vulnerabilities.client import parse_row
from infraportal.vulnerabilities.repository import VulnerabilityRepository

from ..conftest import base_env, load_settings_api, login, make_client, only_apps
from ..vulnerabilities.test_schwachstellen_kern import NOW, SETTINGS, row
from .conftest import AUTH, REPORT, TOKEN, report

OTHER = "Anderes-Passwort-123!"
STAMP = "2026-12-01T00:00:00Z"
NEW_TABS = ("schwachstellen", "firewall", "lizenzen", "sap")
HOST = "web01.firma.example"


def _tabs(page: str) -> list[str]:
    return re.findall(r'<a id="tab-([a-z]+)" href="#', page)


def _counts(page: str) -> dict[str, int]:
    found = re.findall(r'id="tab-([a-z]+)"[^>]*>[^<]*<span class="tab-count">(\d+)</span>', page)
    return {key: int(count) for key, count in found}


def _panel(page: str, key: str) -> str:
    start = page.index(f'id="{key}" data-tab-panel')
    end = page.find("data-tab-panel", start + 40)
    return page[start:] if end < 0 else page[start:end]


def _system_id(client: TestClient) -> int:
    assert client.post(REPORT, json=report(), headers=AUTH).status_code == 200
    return client.app.state.systems.state.repository.list_systems()[0].id  # type: ignore[attr-defined]


def _server_id(database: Database, system_id: int) -> int:
    """Der Server zum System (``servers.system_id``); legt ihn an, wie es das Formular tut."""
    with database.transaction() as conn:
        found = conn.execute("SELECT id FROM servers WHERE system_id = ?", (system_id,)).fetchone()
        if found is not None:
            return found["id"]
        name = conn.execute("SELECT name FROM systems WHERE id = ?", (system_id,)).fetchone()[0]
        created = conn.execute(
            "INSERT INTO servers (system_id, name, created_at, updated_at) VALUES (?, ?, ?, ?)",
            (system_id, name, STAMP, STAMP),
        ).lastrowid
    assert created is not None
    return created


def _add_rules(database: Database, server_id: int, count: int) -> None:
    with database.transaction() as conn:
        address = conn.execute(
            "SELECT id FROM server_addresses WHERE server_id = ? ORDER BY position", (server_id,)
        ).fetchone()
        if address is None:
            address_id = conn.execute(
                "INSERT INTO server_addresses (server_id, position, ip_address)"
                " VALUES (?, 0, '192.0.2.10')",
                (server_id,),
            ).lastrowid
        else:
            address_id = address["id"]
        for number in range(count):
            conn.execute(
                "INSERT INTO firewall_rules (server_id, address_id, server_role, peer, protocol,"
                " ports, port_first, description, created_at, updated_at)"
                " VALUES (?, ?, 'destination', ?, 'tcp', '443', 443, ?, ?, ?)",
                (
                    server_id,
                    address_id,
                    f"198.51.100.{number + 1}",
                    f"Zweck {number}",
                    STAMP,
                    STAMP,
                ),
            )


def _add_findings(database: Database) -> None:
    rows = [
        parse_row(row(plugin=1001, host=HOST, pluginName="Webserver veraltet")),
        parse_row(
            row(
                plugin=1002,
                host=HOST,
                pluginName="Fehlendes Sicherheitsupdate",
                severity={"id": "4", "name": "Critical", "description": ""},
            )
        ),
        # Ein anderer Rechner: gehört nicht in die Akte von web01.
        parse_row(row(plugin=1003, host="db01.firma.example", ip="192.0.2.20", netbiosName="")),
    ]
    VulnerabilityRepository(database).store(rows, [], SETTINGS, now=NOW)


def _add_licenses(database: Database, system_id: int, team: str = "") -> None:
    licenses = LicenseRepository(database)
    licenses.save_license(
        LicenseInput(
            product="Beispiel-Datenbank",
            vendor="Firma A",
            purchased=4,
            used=2,
            ends_on=date(2027, 6, 30),
            system_ids=(system_id,),
            team=team,
        )
    )
    licenses.save_credential(
        CredentialInput(
            name="svc-web01",
            service="Dienstkonto",
            expires_on=date(2027, 3, 31),
            system_ids=(system_id,),
            team=team,
        )
    )


def _add_sap(database: Database, team: str = "") -> None:
    with database.transaction() as conn:
        sap_id = conn.execute(
            "INSERT INTO sap_systems (sid, team, created_at) VALUES ('H01', ?, ?)", (team, STAMP)
        ).lastrowid
        for kind, label in (("system", "H01-System"), ("tenant", "H01-Tenant")):
            conn.execute(
                "INSERT INTO sap_databases (system_id, kind, label, collector, reported_at,"
                " reachable, host) VALUES (?, ?, ?, 'c', ?, 1, ?)",
                (sap_id, kind, label, STAMP, HOST),
            )


def _fill(client: TestClient, settings: Settings, *, team: str = "") -> int:
    """Ein Server mit zwei Funden, drei Regeln, Lizenz, Zugang und einem SAP-System."""
    system = _system_id(client)
    database = Database(settings.database_path)
    _add_findings(database)
    _add_rules(database, _server_id(database, system), 3)
    _add_licenses(database, system, team)
    _add_sap(database, team)
    return system


def _user(settings: Settings, name: str, apps: list[str]) -> Repository:
    repository = Repository(Database(settings.database_path))
    repository.create_user(name, OTHER, ROLE_USER, apps=apps)
    return repository


def test_admin_sees_the_tabs_of_other_apps_with_counts(
    client: TestClient, settings: Settings
) -> None:
    system = _fill(client, settings)
    login(client)
    page = client.get(f"/systems/systems/{system}").text
    tabs = _tabs(page)
    assert set(NEW_TABS) <= set(tabs)
    assert tabs[-1] == "verlauf"
    assert _counts(page) == {
        "schwachstellen": 2,
        "firewall": 3,
        "verbindungen": 4,
        "lizenzen": 2,
        "sap": 1,
    }

    found = _panel(page, "schwachstellen")
    assert "<strong>1</strong> kritisch · <strong>1</strong> hoch" in found
    assert 'href="/vulnerabilities/plugins/1002"' in found
    assert found.index("Fehlendes Sicherheitsupdate") < found.index("Webserver veraltet")
    assert re.search(r'href="/vulnerabilities/hosts/\d+">Alle Funde von web01', found)
    assert "plugins/1003" not in page

    rules = _panel(page, "firewall")
    server = _server_id(Database(settings.database_path), system)
    assert f'href="/firewall/servers/{server}"' in rules
    assert "198.51.100.3" in rules
    assert "Die ersten" not in rules

    licensed = _panel(page, "lizenzen")
    assert re.search(r'href="/licenses/licenses/\d+">Beispiel-Datenbank', licensed)
    assert re.search(r'href="/licenses/credentials/\d+">svc-web01', licensed)
    assert "30.06.2027" in licensed
    assert 'href="/licenses/licenses?q=web01' in licensed

    sap = _panel(page, "sap")
    assert 'href="/sap/systems/H01"' in sap
    assert "H01-Tenant" in sap
    # Kein Formular in den neuen Reitern: nur lesend.
    for key in NEW_TABS:
        assert "<form" not in _panel(page, key)


def test_no_tab_without_content(client: TestClient) -> None:
    system = _system_id(client)
    login(client)
    tabs = _tabs(client.get(f"/systems/systems/{system}").text)
    assert not set(NEW_TABS) & set(tabs)


@pytest.mark.parametrize(
    ("apps", "expected"),
    [
        (["systems"], set()),
        (["systems", "vulnerabilities"], {"schwachstellen"}),
        (["systems", "firewall"], {"firewall"}),
        (["systems", "licenses"], {"lizenzen"}),
        (["systems", "sap"], {"sap"}),
    ],
)
def test_tabs_follow_the_apps_a_user_may_see(
    client: TestClient, settings: Settings, apps: list[str], expected: set[str]
) -> None:
    system = _fill(client, settings)
    _user(settings, "teilweise", apps)
    assert login(client, "teilweise", OTHER).status_code == 303
    page = client.get(f"/systems/systems/{system}").text
    assert set(NEW_TABS) & set(_tabs(page)) == expected
    hidden = {
        "schwachstellen": "Webserver veraltet",
        "firewall": "198.51.100.1",
        "lizenzen": "svc-web01",
        "sap": "H01-Tenant",
    }
    for key, text in hidden.items():
        assert (text in page) == (key in expected), key


def test_a_switched_off_app_has_no_tab(tmp_path: Path) -> None:
    env = {**base_env(tmp_path), "API_TOKEN": TOKEN, **only_apps("systems", "licenses")}
    settings = load_settings_api(env)
    with make_client(settings) as client:
        system = _fill(client, settings)
        login(client)
        page = client.get(f"/systems/systems/{system}").text
    assert set(NEW_TABS) & set(_tabs(page)) == {"lizenzen"}
    assert "Webserver veraltet" not in page
    assert "H01-Tenant" not in page


def test_restricted_user_sees_only_entries_of_own_teams(
    client: TestClient, settings: Settings
) -> None:
    """Lizenz, Zugang und SAP-System eines fremden Sachgebiets fehlen wie in ihrer Anwendung;
    Funde und Regeln hängen am Server und folgen seinem Sachgebiet."""
    system = _fill(client, settings, team="Netz")
    database = Database(settings.database_path)
    with database.transaction() as conn:
        conn.execute("UPDATE servers SET team = 'Team A' WHERE system_id = ?", (system,))
    LicenseRepository(database).save_license(
        LicenseInput(product="Eigene Lizenz", system_ids=(system,), team="Team A")
    )
    repository = _user(
        settings, "eng", ["systems", "vulnerabilities", "firewall", "licenses", "sap"]
    )
    repository.set_teams("eng", ("Team A",), restricted=True)
    assert login(client, "eng", OTHER).status_code == 303
    page = client.get(f"/systems/systems/{system}").text
    assert set(NEW_TABS) & set(_tabs(page)) == {"schwachstellen", "firewall", "lizenzen"}
    assert _counts(page) == {
        "schwachstellen": 2,
        "firewall": 3,
        "verbindungen": 3,
        "lizenzen": 1,
    }
    licensed = _panel(page, "lizenzen")
    assert "Eigene Lizenz" in licensed
    assert "Beispiel-Datenbank" not in page
    assert "svc-web01" not in page
    assert "H01-Tenant" not in page


def test_long_lists_end_with_a_link_into_the_app(client: TestClient, settings: Settings) -> None:
    system = _system_id(client)
    database = Database(settings.database_path)
    server = _server_id(database, system)
    _add_rules(database, server, 30)
    login(client)
    page = client.get(f"/systems/systems/{system}").text
    rules = _panel(page, "firewall")
    assert _counts(page)["firewall"] == 30
    assert rules.count('data-label="Gegenstück"') == 25
    assert "Die ersten 25 von 30." in rules
    assert f'href="/firewall/servers/{server}">Alle Regeln im Firewall-Management' in rules


def test_every_new_tab_has_its_anchor_and_no_id_twice(
    client: TestClient, settings: Settings
) -> None:
    system = _fill(client, settings)
    login(client)
    page = client.get(f"/systems/systems/{system}").text
    for key in NEW_TABS:
        assert f'href="#{key}"' in page
        assert page.count(f'id="{key}"') == 1
    ids = re.findall(r'\bid="([^"]+)"', page)
    assert len(ids) == len(set(ids))


def test_dependency_page_shows_sap_systems_only_with_the_app_right(
    client: TestClient, settings: Settings
) -> None:
    """Die Seite „Abhängigkeiten“ zeigte die SAP-Systeme jedem, sobald die Anwendung SAP
    eingeschaltet war, auch ohne Recht an ihr."""
    _fill(client, settings)
    login(client)
    assert "SAP-Systeme und ihre Server" in client.get("/systems/dependencies").text
    client.cookies.clear()
    _user(settings, "ohnesap", ["systems"])
    assert login(client, "ohnesap", OTHER).status_code == 303
    page = client.get("/systems/dependencies").text
    assert "SAP-Systeme und ihre Server" not in page
    assert "H01-Tenant" not in page


# -- Zweite Liste im Reiter „Firewall“ und Kurzverweise der Übersicht ------------------------
# Ohne die Attribute der Reiter (role, aria-…): geprüft wird über den Link ``href="#…"`` und
# den Bereich ``id="…"``.

PEER = "app01.firma.example"


def _area(page: str, key: str) -> str:
    """Der Bereich ``id="key"`` bis zum nächsten Bereich der Akte."""
    start = page.index(f'id="{key}"')
    end = page.find('class="tab-panel"', start)
    return page[start:] if end < 0 else page[start:end]


def _overview(page: str) -> str:
    return _area(page, "uebersicht")


def _tab_count(page: str, key: str) -> int | None:
    found = re.search(rf'href="#{key}"[^>]*>[^<]*<span class="tab-count">(\d+)</span>', page)
    return int(found.group(1)) if found else None


def _peer_server(
    database: Database, name: str, ip: str, *, team: str = "", with_system: bool = True
) -> int:
    """Ein zweiter Server mit Adresse, auf Wunsch mit eigenem System (wie nach einer Meldung)."""
    with database.transaction() as conn:
        system = None
        if with_system:
            columns = [row["name"] for row in conn.execute("PRAGMA table_info(systems)")]
            source = conn.execute("SELECT * FROM systems ORDER BY id LIMIT 1").fetchone()
            values = {key: source[key] for key in columns if key != "id"}
            values["name"] = name
            if "fqdn" in values:
                values["fqdn"] = name
            marks = ", ".join("?" for _ in values)
            system = conn.execute(
                f"INSERT INTO systems ({', '.join(values)}) VALUES ({marks})",  # noqa: S608
                tuple(values.values()),
            ).lastrowid
        server = conn.execute(
            "INSERT INTO servers (system_id, name, team, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (system, name, team, STAMP, STAMP),
        ).lastrowid
        conn.execute(
            "INSERT INTO server_addresses (server_id, position, ip_address) VALUES (?, 0, ?)",
            (server, ip),
        )
    assert server is not None
    return server


def _rules_to(database: Database, server_id: int, peer: str, count: int = 1) -> None:
    """Regeln am Server ``server_id`` mit dem Gegenstück ``peer``."""
    with database.transaction() as conn:
        address = conn.execute(
            "SELECT id FROM server_addresses WHERE server_id = ?", (server_id,)
        ).fetchone()["id"]
        for number in range(count):
            conn.execute(
                "INSERT INTO firewall_rules (server_id, address_id, server_role, peer, protocol,"
                " ports, port_first, description, created_at, updated_at)"
                " VALUES (?, ?, 'source', ?, 'tcp', ?, ?, ?, ?, ?)",
                (
                    server_id,
                    address,
                    peer,
                    str(8000 + number),
                    8000 + number,
                    f"Fremdregel {number}",
                    STAMP,
                    STAMP,
                ),
            )


def _own_address(database: Database, server_id: int, ip: str = "192.0.2.10") -> None:
    with database.transaction() as conn:
        if conn.execute(
            "SELECT 1 FROM server_addresses WHERE server_id = ?", (server_id,)
        ).fetchone():
            return
        conn.execute(
            "INSERT INTO server_addresses (server_id, position, ip_address) VALUES (?, 0, ?)",
            (server_id, ip),
        )


def _system_of(database: Database, server_id: int) -> int:
    with database.connect() as conn:
        return conn.execute("SELECT system_id FROM servers WHERE id = ?", (server_id,)).fetchone()[
            0
        ]


def test_firewall_tab_lists_rules_of_other_servers(client: TestClient, settings: Settings) -> None:
    system = _fill(client, settings)
    database = Database(settings.database_path)
    peer = _peer_server(database, PEER, "192.0.2.30")
    plain = _peer_server(database, "alt01.firma.example", "192.0.2.31", with_system=False)
    _rules_to(database, peer, "192.0.2.10", 2)
    _rules_to(database, plain, "192.0.2.10")
    # Nicht betroffen: anderes Gegenstück; ein Netz, das die Adresse nur enthält, bleibt im
    # Firewall-Management.
    _rules_to(database, plain, "192.0.2.99")
    _rules_to(database, plain, "192.0.2.0/24")
    login(client)
    page = client.get(f"/systems/systems/{system}").text
    rules = _area(page, "firewall")
    assert _tab_count(page, "firewall") == 6
    assert 'Firewall-Regeln <span class="muted">(3)</span>' in rules
    heading = 'Regeln anderer Server mit diesem Server als Gegenstück <span class="muted">(3)'
    assert heading in rules
    assert rules.index("Firewall-Regeln <span") < rules.index(heading)
    assert rules.count('data-label="Regel bei"') == 3
    assert f'href="/firewall/servers/{peer}">{PEER}</a>' in rules
    assert f'href="/systems/systems/{_system_of(database, peer)}"' in rules
    # Ein Server ohne System bekommt nur den Link ins Firewall-Management.
    assert f'href="/firewall/servers/{plain}">alt01.firma.example</a>' in rules
    assert rules.count(">Server-Akte</a>") == 2
    assert "Fremdregel 1" in rules
    # app01 ist Quelle, dieser Server also Ziel.
    assert '<td data-label="Dieser Server ist">Ziel</td>' in rules
    own = _server_id(database, system)
    assert f'href="/firewall/servers/{own}#referencing"' in rules
    assert "<form" not in rules


def test_second_list_needs_the_firewall_right(client: TestClient, settings: Settings) -> None:
    system = _fill(client, settings)
    database = Database(settings.database_path)
    _rules_to(database, _peer_server(database, PEER, "192.0.2.30"), "192.0.2.10")
    _user(settings, "ohnefw", ["systems", "licenses"])
    assert login(client, "ohnefw", OTHER).status_code == 303
    page = client.get(f"/systems/systems/{system}").text
    assert 'href="#firewall"' not in page
    assert 'id="firewall"' not in page
    assert "Regeln anderer Server" not in page
    assert "Fremdregel" not in page


def test_second_list_follows_the_teams_of_a_restricted_user(
    client: TestClient, settings: Settings
) -> None:
    """Die Regel eines Servers aus einem fremden Sachgebiet fehlt wie im Firewall-Management."""
    system = _fill(client, settings)
    database = Database(settings.database_path)
    with database.transaction() as conn:
        conn.execute("UPDATE servers SET team = 'Team A' WHERE system_id = ?", (system,))
    own_team = _peer_server(database, PEER, "192.0.2.30", team="Team A")
    foreign = _peer_server(database, "fremd01.firma.example", "192.0.2.40", team="Netz")
    _rules_to(database, own_team, "192.0.2.10")
    _rules_to(database, foreign, "192.0.2.10", 2)
    repository = _user(settings, "eng", ["systems", "firewall"])
    repository.set_teams("eng", ("Team A",), restricted=True)
    assert login(client, "eng", OTHER).status_code == 303
    page = client.get(f"/systems/systems/{system}").text
    rules = _area(page, "firewall")
    assert _tab_count(page, "firewall") == 4
    assert rules.count('data-label="Regel bei"') == 1
    assert PEER in rules
    assert "fremd01" not in page
    assert f"/firewall/servers/{foreign}" not in page
    client.cookies.clear()
    login(client)
    assert _tab_count(client.get(f"/systems/systems/{system}").text, "firewall") == 6


def test_firewall_tab_appears_with_only_the_second_list(
    client: TestClient, settings: Settings
) -> None:
    system = _system_id(client)
    database = Database(settings.database_path)
    _own_address(database, _server_id(database, system))
    login(client)
    assert 'href="#firewall"' not in client.get(f"/systems/systems/{system}").text
    _rules_to(database, _peer_server(database, PEER, "192.0.2.30"), "192.0.2.10")
    page = client.get(f"/systems/systems/{system}").text
    assert _tab_count(page, "firewall") == 1
    rules = _area(page, "firewall")
    assert "Regeln anderer Server mit diesem Server als Gegenstück" in rules
    assert "Firewall-Regeln <span" not in rules
    assert 'data-label="Gegenstück"' not in rules


def test_second_list_ends_with_a_link_into_the_app(client: TestClient, settings: Settings) -> None:
    system = _system_id(client)
    database = Database(settings.database_path)
    own = _server_id(database, system)
    _add_rules(database, own, 2)
    _rules_to(database, _peer_server(database, PEER, "192.0.2.30"), "192.0.2.10", 30)
    login(client)
    page = client.get(f"/systems/systems/{system}").text
    rules = _area(page, "firewall")
    assert _tab_count(page, "firewall") == 32
    assert rules.count('data-label="Regel bei"') == 25
    assert "Die ersten 25 von 30." in rules
    assert (
        f'href="/firewall/servers/{own}#referencing">Alle Regeln anderer Server im'
        " Firewall-Management" in rules
    )


def test_overview_links_open_the_tabs_of_the_page(client: TestClient, settings: Settings) -> None:
    system = _fill(client, settings)
    login(client)
    overview = _overview(client.get(f"/systems/systems/{system}").text)
    assert '<a href="#firewall">3 Regeln anzeigen</a>' in overview
    assert '<a href="#lizenzen">1 Lizenz, 1 Zugang anzeigen</a>' in overview
    assert '<a href="#schwachstellen">2 offen</a>' in overview
    assert "1 kritisch, 1 hoch" in overview
    # Kein Verweis mehr in die andere Anwendung an diesen drei Zeilen.
    assert "/firewall/servers/" not in overview
    assert "/licenses/" not in overview
    assert "/vulnerabilities/findings" not in overview


def test_overview_keeps_its_old_rows_without_the_tab(
    client: TestClient, settings: Settings
) -> None:
    """Ohne Reiter (kein Inhalt) bleibt die Zeile, wie sie war: Verweis in die Anwendung oder
    der Hinweis, dass nichts erfasst ist."""
    system = _system_id(client)
    database = Database(settings.database_path)
    server = _server_id(database, system)
    login(client)
    page = client.get(f"/systems/systems/{system}").text
    overview = _overview(page)
    for key in ("firewall", "lizenzen", "schwachstellen"):
        assert f'href="#{key}"' not in page
    assert f'href="/firewall/servers/{server}">Server und Regeln anzeigen</a>' in overview
    assert "keine zugeordnet" in overview
    assert "keine offenen Funde" in overview


def test_overview_rows_follow_the_right_at_the_app(client: TestClient, settings: Settings) -> None:
    system = _fill(client, settings)
    _user(settings, "nurfw", ["systems", "firewall"])
    assert login(client, "nurfw", OTHER).status_code == 303
    page = client.get(f"/systems/systems/{system}").text
    overview = _overview(page)
    assert '<a href="#firewall">3 Regeln anzeigen</a>' in overview
    assert "Lizenzen und Zugänge" not in overview
    assert "<dt>Schwachstellen</dt>" not in overview
    assert 'href="#lizenzen"' not in page
    assert 'href="#schwachstellen"' not in page
