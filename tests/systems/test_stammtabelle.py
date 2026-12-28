"""Seit 1.33.0: Server / Systeme ist die Stammtabelle, der Name ein FQDN (hostnames.py)."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal import dnslookup, hostnames
from infraportal.config import Settings, load_settings
from infraportal.db import _MIGRATIONS, Database, _split_statements, latest_schema_version
from infraportal.dnslookup import Lookup
from infraportal.firewall.models import DuplicateServerError
from infraportal.firewall.repository import Repository as FirewallRepository
from infraportal.firewall.validation import ServerInput
from infraportal.repository import ROLE_VIEWER, Repository, User
from infraportal.systems.models import (
    INVENTORY_EXTERN,
    INVENTORY_NONE,
    ORIGIN_FIREWALL,
    SystemConflictError,
    SystemInUseError,
)
from infraportal.systems.report_parse import parse_report
from infraportal.systems.repositories import SystemRepository

from ..conftest import base_env, csrf_from, load_settings_api, login, system_suggestion_store
from .conftest import AUTH, OTHER, REPORT, report

FQDN = "web01.firma.example"


def no_dns(name: str, suffixes: tuple[str, ...]) -> Lookup:
    return Lookup("", reason="nicht auflösbar")


# --- Namensregel -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("web01.firma.example", "web01.firma.example"),
        ("  WEB01.Firma.Example. ", "web01.firma.example"),
        ("a_b.example.org", "a_b.example.org"),
    ],
)
def test_full_name_is_normalized_without_asking_dns(raw: str, expected: str) -> None:
    assert hostnames.complete(raw, ("firma.example",), finder=no_dns) == expected
    assert hostnames.is_fqdn(expected)


def test_short_name_is_completed_from_the_report_or_from_dns() -> None:
    assert hostnames.complete("WEB01", hint="Web01.Firma.Example", finder=no_dns) == FQDN
    asked: list[tuple[str, tuple[str, ...]]] = []

    def finder(name: str, suffixes: tuple[str, ...]) -> Lookup:
        asked.append((name, suffixes))
        return Lookup("web01.firma.example", ("192.0.2.10",))

    assert hostnames.complete("web01", ("firma.example",), finder=finder) == FQDN
    assert asked == [("web01", ("firma.example",))]
    # Ein FQDN eines anderen Rechners ist kein Hinweis.
    with pytest.raises(hostnames.HostnameError, match="kein vollständiger Name"):
        hostnames.complete("web01", hint="db01.firma.example", finder=no_dns)


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ("", "erforderlich"),
        ("web01", "kein vollständiger Name"),
        ("192.0.2.10", "keine IP-Adresse"),
        ("2001:db8::1", "keine IP-Adresse"),
        ("web 01.example.org", "kein gültiger DNS-Name"),
        ("-web.example.org", "kein gültiger DNS-Name"),
        ("x" * 64 + ".example.org", "kein gültiger DNS-Name"),
        ("müller", "kein gültiger DNS-Name"),
    ],
)
def test_other_names_are_rejected_with_a_reason(raw: str, message: str) -> None:
    with pytest.raises(hostnames.HostnameError, match=message):
        hostnames.complete(raw, ("firma.example",), finder=no_dns)


def test_a_name_resolved_without_suffix_is_not_a_full_name() -> None:
    def bare(name: str, suffixes: tuple[str, ...]) -> Lookup:
        return Lookup("web01", ("192.0.2.10",))

    with pytest.raises(hostnames.HostnameError, match="kein vollständiger Name"):
        hostnames.complete("web01", finder=bare)
    assert not hostnames.is_fqdn("web01")
    assert not hostnames.is_fqdn("Web01.Example.Org")


# --- Migration ---------------------------------------------------------------------------


def test_migration_from_schema_18_links_every_server_to_a_system(tmp_path: Path) -> None:
    # Ohne die Fixture: Sie legt seit 4.0.0 die API-Tokens an und damit die Datenbank.
    path = load_settings(base_env(tmp_path)).database_path
    path.parent.mkdir(parents=True, exist_ok=True)
    stamp = "2026-01-01T00:00:00Z"
    with closing(sqlite3.connect(path)) as conn, conn:
        for script in _MIGRATIONS[:18]:
            for statement in _split_statements(script):
                conn.execute(statement)
        conn.execute("PRAGMA user_version = 18")
        conn.executemany(
            "INSERT INTO servers (id, name, created_at, updated_at) VALUES (?, ?, ?, ?)",
            [(7, "WEB01", stamp, stamp), (8, "db01.firma.example", stamp, stamp)],
        )
        conn.execute(
            "INSERT INTO systems (id, name, fqdn, first_report_at, last_report_at, report_count)"
            " VALUES (3, 'web01', 'web01.firma.example', ?, ?, 4)",
            (stamp, stamp),
        )
        conn.execute(
            "INSERT INTO system_software (system_id, name, version) VALUES (3, 'Editor', '1.0')"
        )
    Database(path).migrate()
    assert Database(path).schema_version() == latest_schema_version() >= 19
    with closing(sqlite3.connect(path)) as conn:
        systems = conn.execute(
            "SELECT id, name, report_count, inventory, origin FROM systems ORDER BY id"
        ).fetchall()
        servers = conn.execute("SELECT id, name, system_id FROM servers ORDER BY id").fetchall()
        software = conn.execute("SELECT system_id, name FROM system_software").fetchall()
    # Das gemeldete System bleibt und gilt als extern; der zweite Server bekommt ein System.
    assert systems == [
        (3, "web01", 4, "extern", "report"),
        (4, "db01.firma.example", 0, "auto", "firewall"),
    ]
    assert servers == [(7, "WEB01", 3), (8, "db01.firma.example", 4)]
    assert software == [(3, "Editor")]
    repository = SystemRepository(Database(path))
    assert [s.name for s in repository.incomplete_systems()] == ["web01"]
    assert repository.server_ids() == {3: 7, 4: 8}


# --- Datenschicht ------------------------------------------------------------------------


def actor(settings: Settings) -> User:
    with closing(sqlite3.connect(settings.database_path)) as conn:
        row = conn.execute("SELECT id, username FROM users ORDER BY id LIMIT 1").fetchone()
    return User(id=row[0], username=row[1], role="admin")


def server(name: str, ip: str = "192.0.2.10") -> ServerInput:
    return ServerInput(name=name, ip_address=ip).validated()


def test_a_new_server_creates_its_system_and_renaming_follows(
    client: TestClient, settings: Settings
) -> None:
    database = Database(settings.database_path)
    firewall, systems = FirewallRepository(database), SystemRepository(database)
    server_id = firewall.create_server(server(FQDN), actor(settings))
    created = systems.find_by_name(FQDN)
    assert created is not None
    assert (created.inventory, created.origin, created.report_count) == (
        INVENTORY_NONE,
        ORIGIN_FIREWALL,
        0,
    )
    assert not created.has_report
    assert systems.server_ids() == {created.id: server_id}

    assert firewall.update_server(server_id, server("web02.firma.example"))
    renamed = systems.get_system(created.id)
    assert renamed is not None
    assert renamed.name == "web02.firma.example"
    assert systems.count_systems() == 1
    assert systems.find_by_name(FQDN) is None


def test_renaming_a_server_onto_an_existing_system_makes_them_one(
    client: TestClient, settings: Settings
) -> None:
    database = Database(settings.database_path)
    firewall, systems = FirewallRepository(database), SystemRepository(database)
    reported = systems.store_report(parse_report(report(name=FQDN))).system_id
    server_id = firewall.create_server(server("alt.firma.example"), actor(settings))
    assert systems.count_systems() == 2

    assert firewall.update_server(server_id, server(FQDN))
    # Es bleibt das System mit den gemeldeten Daten; das leere fällt weg.
    assert systems.count_systems() == 1
    assert systems.server_ids() == {reported: server_id}
    assert firewall.get_server(server_id).name == FQDN


def test_first_report_takes_over_a_system_with_the_short_name(
    client: TestClient, settings: Settings
) -> None:
    database = Database(settings.database_path)
    firewall, systems = FirewallRepository(database), SystemRepository(database)
    # Altbestand: Die Datenschicht prüft den Namen nicht, das tut das Formular.
    server_id = firewall.create_server(server("WEB01"), actor(settings))
    legacy = systems.find_by_name("web01")
    assert legacy is not None
    assert not legacy.name_complete

    result = systems.store_report(parse_report(report(name=FQDN)))
    assert (result.system_id, result.created, result.changes) == (legacy.id, False, 0)
    taken = systems.get_system(legacy.id)
    assert taken is not None
    assert (taken.name, taken.inventory, taken.report_count) == (FQDN, INVENTORY_EXTERN, 1)
    assert taken.name_complete
    assert taken.has_report
    assert taken.first_report_at == taken.last_report_at
    assert systems.changes(legacy.id) == []
    assert firewall.get_server(server_id).name == FQDN
    assert systems.count_systems() == 1


def test_two_servers_do_not_become_one(client: TestClient, settings: Settings) -> None:
    database = Database(settings.database_path)
    firewall, systems = FirewallRepository(database), SystemRepository(database)
    # Zwei Systeme mit Daten werden seit 1.34.0 eines: test_zertifikate_systeme.py.
    first = systems.store_report(parse_report(report(name=FQDN))).system_id

    one = firewall.create_server(server("a.firma.example"), actor(settings))
    firewall.create_server(server("b.firma.example", "192.0.2.11"), actor(settings))
    # Das Firewall-Management meldet den doppelten Servernamen selbst ...
    with pytest.raises(DuplicateServerError):
        firewall.update_server(one, server("b.firma.example"))
    # ... und über die Systeme lassen sich zwei Server ebenso wenig zu einem machen.
    with pytest.raises(SystemConflictError, match="Firewall-Management"):
        systems.rename_system(systems.find_by_name("a.firma.example").id, "b.firma.example")
    # Nichts wurde verändert.
    assert firewall.get_server(one).name == "a.firma.example"
    assert systems.get_system(first).name == FQDN
    assert systems.count_systems() == 3


def test_a_system_with_a_server_is_not_deleted_and_inventory_is_checked(
    client: TestClient, settings: Settings
) -> None:
    database = Database(settings.database_path)
    firewall, systems = FirewallRepository(database), SystemRepository(database)
    server_id = firewall.create_server(server(FQDN), actor(settings))
    system = systems.find_by_name(FQDN)
    assert system is not None
    with pytest.raises(SystemInUseError, match="Firewall-Management"):
        systems.delete_system(system.id)
    assert systems.set_inventory(system.id, INVENTORY_NONE)
    assert systems.get_system(system.id).inventory == INVENTORY_NONE
    with pytest.raises(ValueError, match="unbekannter Wert"):
        systems.set_inventory(system.id, "manchmal")
    # Der gelöschte Server lässt das System stehen: Es ist die Quelle, nicht der Server.
    assert firewall.delete_server(server_id)
    assert systems.get_system(system.id) is not None
    assert systems.delete_system(system.id)


# --- API ---------------------------------------------------------------------------------


def test_api_stores_the_full_name_and_rejects_a_short_one_it_cannot_complete(
    client: TestClient,
) -> None:
    stored = client.post(REPORT, headers=AUTH, json=report(name="WEB01"))
    assert stored.status_code == 200
    assert stored.json()["name"] == FQDN
    again = client.post(REPORT, headers=AUTH, json=report(name=FQDN.upper()))
    assert again.json() == {"id": 1, "name": FQDN, "created": False, "changes": 0, "software": 2}

    missing = client.post(REPORT, headers=AUTH, json=report(name="db01", fqdn="db01"))
    assert missing.status_code == 422
    assert missing.json()["detail"].startswith("name: Server / System: „db01“")
    address = client.post(REPORT, headers=AUTH, json=report(name="192.0.2.10"))
    assert address.status_code == 422
    listed = client.get("/api/v1/systems", headers={"Authorization": "Bearer " + "r" * 40})
    assert [(s["name"], s["inventory"]) for s in listed.json()] == [(FQDN, "extern")]


def test_api_completes_a_short_name_with_the_dns_suffixes(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from infraportal.web import create_app

    def resolve(name: str) -> tuple[str, ...]:
        if name == "db01.firma.example":
            return ("192.0.2.20",)
        raise OSError("unbekannt")

    monkeypatch.setattr(dnslookup, "_resolve", resolve)
    settings = load_settings_api(
        {**base_env(tmp_path), "API_TOKEN": "t" * 40, "DNS_SEARCH_SUFFIXES": "firma.example"}
    )
    app = create_app(settings, start_scheduler=False)
    with TestClient(app, base_url="https://portal.example.test") as client:
        stored = client.post(REPORT, headers=AUTH, json=report(name="DB01", fqdn="DB01"))
    assert stored.status_code == 200
    assert stored.json()["name"] == "db01.firma.example"


# --- Oberfläche --------------------------------------------------------------------------


def post_server(client: TestClient, path: str, name: str, ip: str = "192.0.2.10"):
    form = client.get(path)
    return client.post(
        path,
        data={
            "name": name,
            "ip_address": ip,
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


def test_firewall_form_wants_the_full_name(client: TestClient, settings: Settings) -> None:
    login(client)
    short = post_server(client, "/systems/servers/new?back=firewall", "web01")
    assert short.status_code == 400
    assert "kein vollständiger Name (FQDN)" in short.text
    address = post_server(client, "/systems/servers/new?back=firewall", "192.0.2.10")
    assert address.status_code == 400
    assert "keine IP-Adresse" in address.text

    created = post_server(client, "/systems/servers/new?back=firewall", " WEB01.Firma.Example. ")
    assert created.status_code == 303
    assert FQDN in client.get("/firewall/servers/1").text
    systems = client.get("/systems/").text
    assert FQDN in systems
    assert "noch keine Daten" in systems
    assert "Name unvollständig" not in systems
    assert "Namen bereinigen" not in systems


def test_an_older_short_name_can_still_be_edited_but_not_introduced(
    client: TestClient, settings: Settings
) -> None:
    database = Database(settings.database_path)
    server_id = FirewallRepository(database).create_server(server("ALT01"), actor(settings))
    login(client)
    path = f"/systems/servers/{server_id}/edit?back=firewall"
    unchanged = post_server(client, path, "alt01", ip="192.0.2.77")
    assert unchanged.status_code == 303
    kept = FirewallRepository(database).get_server(server_id)
    assert (kept.name, kept.ip_addresses) == ("ALT01", ("192.0.2.77",))

    other_short = post_server(client, path, "neu01", ip="192.0.2.77")
    assert other_short.status_code == 400
    assert "kein vollständiger Name (FQDN)" in other_short.text
    full = post_server(client, path, "alt01.firma.example", ip="192.0.2.77")
    assert full.status_code == 303
    assert SystemRepository(database).incomplete_systems() == []


def test_names_page_proposes_and_applies_full_names(client: TestClient, settings: Settings) -> None:
    database = Database(settings.database_path)
    systems = SystemRepository(database)
    # Altbestand: eine Meldung unter dem Kurznamen und ein Server ohne Meldung.
    reported = systems.store_report(parse_report(report(name="WEB01"))).system_id
    FirewallRepository(database).create_server(server("db01", "192.0.2.20"), actor(settings))
    login(client)

    listed = client.get("/systems/").text
    assert "Namen bereinigen (2)" in listed
    assert listed.count("Name unvollständig") == 2
    page = client.get("/systems/names").text
    assert f'value="{FQDN}"' in page
    assert "Alle 1 Vorschläge übernehmen" in page
    assert 'aria-label="Neuer Name für db01"' in page

    applied = client.post("/systems/names/apply", data={"csrf_token": csrf_from(page), "dns": ""})
    assert applied.status_code == 200
    assert "1 Name übernommen." in applied.text
    assert systems.get_system(reported).name == FQDN
    assert [s.name for s in systems.incomplete_systems()] == ["db01"]

    stub = systems.find_by_name("db01")
    wrong = client.post(
        f"/systems/systems/{stub.id}/rename",
        data={"csrf_token": csrf_from(page), "name": "db01", "back": "names"},
    )
    assert wrong.status_code == 400
    assert "kein vollständiger Name (FQDN)" in wrong.text
    done = client.post(
        f"/systems/systems/{stub.id}/rename",
        data={"csrf_token": csrf_from(page), "name": "DB01.firma.example", "back": "names"},
        follow_redirects=False,
    )
    assert done.headers["location"] == "/systems/names?msg=renamed"
    assert "Alle Server tragen einen vollständigen Namen." in client.get("/systems/names").text
    assert FirewallRepository(database).get_server(1).name == "db01.firma.example"


def test_detail_shows_and_changes_the_inventory_and_read_only_users_may_not(
    client: TestClient, settings: Settings
) -> None:
    client.post(REPORT, headers=AUTH, json=report())
    Repository(Database(settings.database_path)).create_user(
        "mit", OTHER, ROLE_VIEWER, apps=["systems"]
    )
    login(client)
    detail = client.get("/systems/systems/1").text
    # Seit 3.51.0 zeigt die Seite nur den Stand; geändert wird im Dialog „Bearbeiten“
    # (test_ansicht_server.py). Der alte Weg per POST bleibt bestehen.
    assert "<dd>extern<br>" in detail
    assert "Meldung über die API" in detail
    changed = client.post(
        "/systems/systems/1/inventory",
        data={"csrf_token": csrf_from(detail), "inventory": "none"},
        follow_redirects=False,
    )
    assert changed.headers["location"] == "/systems/systems/1?msg=inventory"
    after = client.get("/systems/systems/1?msg=inventory").text
    assert "<dd>keine<br>" in after
    assert "Die Inventarisierung wurde geändert." in after
    unknown = client.post(
        "/systems/systems/1/inventory", data={"csrf_token": csrf_from(detail), "inventory": "x"}
    )
    assert unknown.status_code == 400
    rename = client.get("/systems/systems/1/rename").text
    assert "Server umbenennen" in rename
    client.post("/logout", data={"csrf_token": csrf_from(client.get("/account").text)})

    login(client, "mit", OTHER)
    plain = client.get("/systems/systems/1").text
    assert "<select" not in plain
    assert "/systems/systems/1/rename" not in plain
    token = csrf_from(plain) if 'name="csrf_token"' in plain else "x"
    assert client.get("/systems/names").status_code == 403
    assert client.get("/systems/systems/1/rename").status_code == 403
    for path, data in (
        ("/systems/systems/1/inventory", {"inventory": "auto"}),
        ("/systems/systems/1/rename", {"name": "x.firma.example"}),
        ("/systems/names/apply", {"dns": ""}),
    ):
        assert client.post(path, data={"csrf_token": token, **data}).status_code == 403


def test_delete_page_says_why_a_system_with_a_server_stays(
    client: TestClient, settings: Settings
) -> None:
    database = Database(settings.database_path)
    FirewallRepository(database).create_server(server(FQDN), actor(settings))
    login(client)
    confirm = client.get("/systems/systems/1/delete").text
    refused = client.post("/systems/systems/1/delete", data={"csrf_token": csrf_from(confirm)})
    assert refused.status_code == 400
    assert "als Server im Firewall-Management" in refused.text
    assert "Bitte zuerst dort löschen oder ändern." in refused.text
    assert SystemRepository(database).count_systems() == 1


# --- Vorschlagsliste ---------------------------------------------------------------------


def test_renaming_in_the_suggestion_list_reaches_server_and_system(
    client: TestClient, settings: Settings
) -> None:
    database = Database(settings.database_path)
    firewall, systems = FirewallRepository(database), SystemRepository(database)
    server_id = firewall.create_server(server(FQDN), actor(settings))
    store = system_suggestion_store(database, settings.enabled_apps)
    assert FQDN in store.for_forms()["system"]
    with pytest.raises(ValueError, match="kein vollständiger Name"):
        store.rename("system", FQDN, "web02", apply_to_records=True)
    store.rename("system", FQDN, "Web02.Firma.Example", apply_to_records=True)
    assert firewall.get_server(server_id).name == "web02.firma.example"
    assert [s.name for s in systems.list_systems()] == ["web02.firma.example"]
    assert systems.server_ids() == {1: server_id}


# --- Groß geschriebene FQDN (2.4.1) ---------------------------------------------------------


def test_upper_case_full_names_are_lowercased_at_start(settings: Settings) -> None:
    from ..conftest import make_client

    database = Database(settings.database_path)
    database.migrate()
    stamp = "2026-01-01T00:00:00Z"
    with closing(sqlite3.connect(settings.database_path)) as conn, conn:
        conn.executemany(
            "INSERT INTO systems (id, name, first_report_at, last_report_at, report_count)"
            " VALUES (?, ?, ?, ?, 0)",
            [
                (1, "SRV01.Firma.Example", stamp, stamp),
                (2, "DB02", stamp, stamp),
                (3, "web03.firma.example", stamp, stamp),
            ],
        )
        conn.execute(
            "INSERT INTO servers (id, name, system_id, created_at, updated_at)"
            " VALUES (5, 'SRV01.Firma.Example', 1, ?, ?)",
            (stamp, stamp),
        )
    systems = SystemRepository(database)
    assert [s.name for s in systems.incomplete_systems()] == ["DB02", "SRV01.Firma.Example"]
    with make_client(settings):
        pass
    with closing(sqlite3.connect(settings.database_path)) as conn:
        names = conn.execute("SELECT id, name FROM systems ORDER BY id").fetchall()
        server = conn.execute("SELECT name, system_id FROM servers WHERE id = 5").fetchone()
        entries = conn.execute(
            "SELECT actor, action, target FROM audit_log WHERE action = 'Server umbenennen'"
        ).fetchall()
    # Nur die Schreibweise ändert sich; der Kurzname bleibt für „Namen bereinigen“.
    assert names == [(1, "srv01.firma.example"), (2, "DB02"), (3, "web03.firma.example")]
    assert server == ("srv01.firma.example", 1)
    assert [s.name for s in systems.incomplete_systems()] == ["DB02"]
    assert entries == [
        (
            "System",
            "Server umbenennen",
            "SRV01.Firma.Example → srv01.firma.example (beim Start klein geschrieben)",
        )
    ]
    # Ein zweiter Start ändert nichts mehr.
    assert systems.lowercase_names() == []
