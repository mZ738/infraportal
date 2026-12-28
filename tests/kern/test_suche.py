"""Seit 3.24.0: Suche über alle Anwendungen.

Durchsucht werden die gespeicherten Daten des Portals; jeder
sieht nur Treffer aus Anwendungen, die er öffnen darf; keine Abfrage ans AD oder an Azure DevOps.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import Settings, load_settings
from infraportal.db import Database
from infraportal.repository import ROLE_VIEWER, Repository
from infraportal.web import create_app
from infraportal.web.search import PER_KIND, kinds, like_pattern

from ..conftest import base_env, login

OTHER = "Ein-anderes-Passwort-2026!"
BASE = "https://devops.example.test/Sammlung"
NOW = "2026-11-01T08:00:00Z"


def insert(conn: sqlite3.Connection, table: str, **values: object) -> int:
    """Eine Zeile mit den genannten Werten; Pflichtspalten ohne Vorgabe bekommen leer bzw. 0,
    Verweise auf andere Tabellen die 1 (den ersten Benutzer gibt es nach dem Start immer)."""
    row = dict(values)
    references = {entry[3] for entry in conn.execute(f"PRAGMA foreign_key_list({table})")}
    for _, name, kind, notnull, default, primary in conn.execute(f"PRAGMA table_info({table})"):
        if name in row or not notnull or default is not None or primary:
            continue
        number = "INT" in kind.upper() or "REAL" in kind.upper()
        row[name] = 1 if name in references else 0 if number else ""
    columns = ", ".join(row)
    marks = ", ".join("?" for _ in row)
    cursor = conn.execute(f"INSERT INTO {table} ({columns}) VALUES ({marks})", tuple(row.values()))  # noqa: S608
    return cursor.lastrowid or 0


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return load_settings({**base_env(tmp_path), "AZDO_URL": BASE, "AZDO_PAT": "p" * 52})


@pytest.fixture
def client(settings: Settings):
    app = create_app(settings, start_scheduler=False)
    with TestClient(app, base_url="https://portal.example.test") as test_client:
        database = Database(settings.database_path)
        with database.transaction() as conn:
            system = insert(
                conn,
                "systems",
                name="web01",
                fqdn="web01.firma.example",
                os_name="Windows Server 2022",
            )
            insert(conn, "system_addresses", system_id=system, position=0, ip_address="10.20.30.41")
            server = insert(
                conn,
                "servers",
                name="web01",
                description="Webserver Kundenportal",
                team="Betrieb",
                created_at=NOW,
                updated_at=NOW,
            )
            insert(
                conn,
                "server_addresses",
                server_id=server,
                position=0,
                ip_address="10.20.30.41",
                vlan=7,
            )
            insert(
                conn,
                "firewall_rules",
                server_id=server,
                server_role="source",
                peer="db01.firma.example",
                protocol="tcp",
                ports="1433",
                port_first=1433,
                description="Datenbank Kundenportal",
                created_at=NOW,
                updated_at=NOW,
            )
            insert(
                conn,
                "certificates",
                fingerprint_sha256="ab" * 32,
                common_name="portal.firma.example",
                label="Kundenportal extern",
                subject="CN=portal.firma.example",
                issuer="CN=Beispiel CA",
                issuer_common_name="Beispiel CA",
                serial_number="0A1B",
                not_before=NOW,
                not_after="2027-03-01T00:00:00Z",
                pem="-",
                subject_alt_names_json="[]",
                key_usage_json="[]",
                extended_key_usage_json="[]",
                created_at=NOW,
            )
            insert(
                conn,
                "software_products",
                name="Kundenportal Client",
                folder="\\\\share\\sw\\kundenportal",
                created_at=NOW,
            )
            insert(
                conn,
                "software_products",
                name="Kundenportal Altlast",
                folder="x",
                ignored=1,
                created_at=NOW,
            )
            sap = insert(
                conn,
                "sap_systems",
                sid="ABC",
                description="Kundenportal Produktion",
                created_at=NOW,
            )
            insert(
                conn,
                "sap_databases",
                kind="system",
                system_id=sap,
                host="hana-abc.firma.example",
                db_name="ABC",
                label="ABC",
            )
            insert(
                conn,
                "vuln_plugins",
                plugin_id=4711,
                name="Kundenportal Framework veraltet",
                cve="CVE-2026-12345",
                family="Web",
                severity=4,
            )
            insert(
                conn,
                "vuln_hosts",
                key="h1",
                name="web01",
                dns_name="web01.firma.example",
                ip="10.20.30.41",
                os="Windows",
            )
            insert(
                conn,
                "board_tickets",
                id=48211,
                title="Kundenportal: Transport hängt",
                project="Projekt A",
                type="Aufgabe",
                state="Aktiv",
                priority="Hoch",
                changed_at=NOW,
                assigned=1,
            )
            insert(
                conn,
                "ticket_orders",
                created_at=NOW,
                username="admin",
                work_item_id=48300,
                project="Projekt A",
                parent_id=1,
                path="Epic",
                title="Kundenportal Zertifikat tauschen",
                tenants="",
                assigned_to="",
            )
            insert(
                conn,
                "licenses",
                product="Planungssoftware Pro",
                vendor="Beispiel GmbH",
                license_number="LIZ-0815",
                team="Betrieb",
                tenants="Mandant A",
                ends_on="2027-06-30",
                created_at=NOW,
                updated_at=NOW,
            )
            insert(
                conn,
                "license_pools",
                name="Pool Planung",
                team="Betrieb",
                created_at=NOW,
                updated_at=NOW,
            )
            insert(
                conn,
                "credentials",
                name="svc-planung",
                service="Planungsserver",
                owner="Team Betrieb",
                note="Hinweis nur im Zugang",
                team="Netz",
                expires_on="2027-01-31",
                created_at=NOW,
                updated_at=NOW,
            )
            insert(
                conn,
                "tasks",
                title="Planung für das Quartal",
                description="Beschreibung wird nicht durchsucht",
                team="Betrieb",
                created_at=NOW,
                updated_at=NOW,
            )
            for number in range(PER_KIND + 3):
                insert(
                    conn,
                    "systems",
                    name=f"knoten{number:02d}",
                    fqdn=f"knoten{number:02d}.firma.example",
                )
        yield test_client


def test_one_word_finds_hits_in_every_app(client: TestClient) -> None:
    login(client)
    page = client.get("/search", params={"q": "kundenportal"}).text
    assert "8 Treffer für „kundenportal“." in page
    for href in (
        "/firewall/servers/1",
        "/certmanager/certificates/1",
        "/software/products/1",
        "/sap/systems/ABC",
        "/vulnerabilities/plugins/4711",
        f"{BASE}/Projekt%20A/_workitems/edit/48211/",
        f"{BASE}/Projekt%20A/_workitems/edit/48300/",
    ):
        assert f'href="{href}"' in page
    # Ausgeblendete Produkte bleiben ausgeblendet; Tickets öffnen in einem neuen Tab.
    assert "Kundenportal Altlast" not in page
    assert 'target="_blank" rel="noopener noreferrer"' in page
    assert "Webserver Kundenportal · Betrieb" in page
    assert "gültig bis 2027-03-01" in page
    # Je Anwendung ein Abschnitt mit ihrem Symbol.
    assert '<span class="tile-icon tone-certmanager">' in page
    assert page.count('<h2 class="search-app">') == 7


def test_names_addresses_numbers_and_several_words(client: TestClient) -> None:
    login(client)

    def hrefs(q: str) -> str:
        return client.get("/search", params={"q": q}).text

    by_ip = hrefs("10.20.30.41")
    for href in ("/systems/systems/1", "/firewall/servers/1", "/vulnerabilities/hosts/1"):
        assert f'href="{href}"' in by_ip
    assert "Server web01 · VLAN 7" in by_ip
    assert 'href="/vulnerabilities/plugins/4711"' in hrefs("CVE-2026-12345")
    assert 'href="/vulnerabilities/plugins/4711"' in hrefs("4711")
    assert "edit/48211/" in hrefs("48211")
    assert 'href="/certmanager/certificates/1"' in hrefs("0a1b")
    # Alle Wörter müssen vorkommen, in beliebigen Spalten derselben Zeile.
    both = hrefs("db01 1433")
    assert 'href="/firewall/servers/1"' in both
    assert "1 Treffer" in both
    assert "Kein Treffer für „db01 gibtesnicht“" in hrefs("db01 gibtesnicht")


def test_input_is_text_not_a_pattern_and_not_html(client: TestClient) -> None:
    login(client)
    assert like_pattern("50%_a\\b") == "%50\\%\\_a\\\\b%"
    # % und _ sind keine Platzhalter: sonst träfe „%%“ alles.
    assert "Kein Treffer" in client.get("/search", params={"q": "%%"}).text
    assert "Kein Treffer" in client.get("/search", params={"q": "we_01"}).text
    page = client.get("/search", params={"q": "<script>x</script>'; DROP TABLE systems;--"}).text
    assert "<script>x" not in page
    assert "&lt;script&gt;x" in page
    assert "Kein Treffer" in page
    assert 'href="/systems/systems/1"' in client.get("/search", params={"q": "web01"}).text


def test_short_empty_and_many_hits(client: TestClient) -> None:
    login(client)
    empty = client.get("/search").text
    assert "Durchsucht die gespeicherten Daten von" in empty
    assert "Das Active Directory selbst durchsucht die Suche nicht." in empty
    assert (
        "Bitte mindestens zwei Zeichen eingeben." in client.get("/search", params={"q": "w"}).text
    )
    many = client.get("/search", params={"q": "knoten"}).text
    assert many.count('href="/systems/systems/') == PER_KIND
    assert f"Mehr als {PER_KIND} Treffer dieser Art" in many


def test_hits_only_from_apps_the_user_may_open(client: TestClient, settings: Settings) -> None:
    assert client.get("/search", follow_redirects=False).status_code == 303
    Repository(Database(settings.database_path)).create_user(
        "liest", OTHER, ROLE_VIEWER, apps=["certmanager", "sap"]
    )
    assert login(client, "liest", OTHER).status_code == 303
    page = client.get("/search", params={"q": "kundenportal"}).text
    assert 'href="/certmanager/certificates/1"' in page
    assert 'href="/sap/systems/ABC"' in page
    assert "2 Treffer" in page
    for hidden in ("/firewall/", "/software/", "/vulnerabilities/", "_workitems", "Webserver"):
        assert hidden not in page
    assert "Kein Treffer für „web01“" in client.get("/search", params={"q": "web01"}).text
    assert (
        "Durchsucht die gespeicherten Daten von Zertifikatsinventar, SAP, Neuigkeiten."
        in client.get("/search").text
    )


def test_licenses_credentials_and_tasks_are_found(client: TestClient, settings: Settings) -> None:
    """Seit 3.47.0 (Entscheidung „Verweise per #“): Lizenzen, Lizenzpools, Zugänge, Aufgaben."""
    login(client)
    page = client.get("/search", params={"q": "planung"}).text
    assert "4 Treffer für „planung“." in page
    for href in (
        "/licenses/licenses/1",
        "/licenses/pools/1",
        "/licenses/credentials/1",
        "/tasks/1",
    ):
        assert f'href="{href}"' in page
    for kind in ("Lizenz", "Lizenzpool", "Zugang", "Aufgabe"):
        assert f'<h3 class="search-kind">{kind}</h3>' in page
    assert "Beispiel GmbH · Betrieb · bis 2027-06-30" in page
    assert "Planungsserver · Netz · läuft ab 2027-01-31" in page
    assert "Betrieb · Offen" in page
    # Lizenznummer und Mandant treffen; Bemerkungen und Beschreibungen nicht.
    assert 'href="/licenses/licenses/1"' in client.get("/search", params={"q": "liz-0815"}).text
    assert 'href="/licenses/licenses/1"' in client.get("/search", params={"q": "mandant a"}).text
    assert "Kein Treffer" in client.get("/search", params={"q": "Hinweis nur"}).text
    assert "Kein Treffer" in client.get("/search", params={"q": "nicht durchsucht"}).text

    # Dieselben Regeln wie überall: nur Anwendungen, die man öffnen darf, nur eigene Sachgebiete.
    users = Repository(Database(settings.database_path))
    users.create_user("lizenz", OTHER, ROLE_VIEWER, apps=["licenses"])
    client.cookies.clear()
    assert login(client, "lizenz", OTHER).status_code == 303
    page = client.get("/search", params={"q": "planung"}).text
    assert "3 Treffer" in page
    assert "/tasks/" not in page
    users.set_teams("lizenz", ("Netz",), restricted=True)
    page = client.get("/search", params={"q": "planung"}).text
    assert "1 Treffer" in page
    assert 'href="/licenses/credentials/1"' in page
    assert "Planungssoftware" not in page
    users.create_user("ohne", OTHER, ROLE_VIEWER, apps=["sap"])
    client.cookies.clear()
    assert login(client, "ohne", OTHER).status_code == 303
    assert "Kein Treffer" in client.get("/search", params={"q": "planung"}).text


def test_the_bar_offers_the_search_everywhere(client: TestClient) -> None:
    login(client)
    field = '<form method="get" action="/search" role="search" class="portal-search">'
    for path in ("/", "/adcompare/", "/ticketboard/", "/account"):
        assert field in client.get(path).text
    assert 'name="q" maxlength="100" placeholder="Suchen" autocomplete="off" value="web01"' in (
        client.get("/search", params={"q": "web01"}).text
    )


def test_without_azure_devops_tickets_have_no_address(tmp_path: Path) -> None:
    plain = load_settings(base_env(tmp_path))
    app = create_app(plain, start_scheduler=False)
    with TestClient(app, base_url="https://portal.example.test") as other:
        with Database(plain.database_path).transaction() as conn:
            insert(
                conn,
                "board_tickets",
                id=7,
                title="Ohne Adresse",
                project="P",
                type="T",
                state="S",
                priority="",
                changed_at=NOW,
                assigned=0,
            )
        login(other)
        assert "Kein Treffer" in other.get("/search", params={"q": "Ohne Adresse"}).text


def test_every_kind_names_columns_of_its_table(settings: Settings) -> None:
    """Die Abfragen sind von Hand geschrieben; jede muss gegen das aktuelle Schema laufen."""
    database = Database(settings.database_path)
    database.migrate()
    with database.connect() as conn:
        for kind in kinds(lambda project, number: "x"):
            haystack = " || ".join(f"coalesce({column}, '')" for column in kind.columns)
            where = f" AND {kind.where}" if kind.where else ""
            conn.execute(
                f"SELECT {kind.select} FROM {kind.table} WHERE ({haystack}) LIKE ?{where}"  # noqa: S608
                f" ORDER BY {kind.order} LIMIT 1",
                ("%x%",),
            ).fetchall()
