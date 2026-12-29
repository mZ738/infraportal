"""Anwendung Systeme (seit 1.30.0): Meldung über die API, Verlauf, Oberfläche, Rechte."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import Settings, load_settings
from infraportal.db import _MIGRATIONS, Database, _split_statements, latest_schema_version
from infraportal.repository import ROLE_USER, ROLE_VIEWER, Repository
from infraportal.systems.models import CHANGE_ADDED, CHANGE_OS, CHANGE_REMOVED, CHANGE_VERSION
from infraportal.systems.report_parse import ReportError, parse_report
from infraportal.systems.repositories import SystemRepository
from infraportal.web import create_app

from ..conftest import TEST_PASSWORD, base_env, csrf_from, load_settings_api, login, only_apps
from .conftest import AUTH, OTHER, READ_AUTH, REPORT, TOKEN, report

# --- Meldung prüfen ----------------------------------------------------------------------


def test_report_is_parsed_and_network_is_computed_by_the_portal() -> None:
    parsed = parse_report(report(addresses=[{"ip": "192.0.2.10", "prefix": "24", "network": "x"}]))
    assert parsed.name == "web01"
    assert parsed.addresses[0].network == "192.0.2.0/24"
    assert parsed.last_boot == datetime(2026, 11, 14, 6, 0, tzinfo=UTC)
    assert [item.name for item in parsed.software] == ["Agent", "Editor"]


@pytest.mark.parametrize(
    ("change", "field"),
    [
        ({"name": ""}, "name"),
        ({"name": "web 01"}, "name"),
        ({"name": "x" * 101}, "name"),
        ({"os": {"family": "amiga"}}, "os.family"),
        ({"os": {"last_boot": "gestern"}}, "os.last_boot"),
        ({"os": {"last_boot": "2026-11-14T06:00:00"}}, "os.last_boot"),
        ({"os": {"last_update": "12.11.2026"}}, "os.last_update"),
        ({"addresses": [{"ip": "nicht"}]}, "addresses[0].ip"),
        ({"addresses": [{"ip": "192.0.2.1", "prefix": "33"}]}, "addresses[0].prefix"),
        ({"addresses": "192.0.2.1"}, "addresses"),
        ({"software": [{"name": "A", "installed": "bald"}]}, "software[0].installed"),
        ({"software": [{"name": "A"}] * 5001}, "software"),
    ],
)
def test_invalid_report_names_the_field(change: dict, field: str) -> None:
    with pytest.raises(ReportError, match=field.replace("[", r"\[").replace("]", r"\]")):
        parse_report(report(**change))


def test_report_drops_nameless_and_duplicate_software() -> None:
    parsed = parse_report(
        report(
            software=[
                {"name": "A", "version": "1"},
                {"name": "a", "version": "1"},
                {"name": "", "version": "9"},
                {"name": "A", "version": "2"},
            ]
        )
    )
    assert [(item.name, item.version) for item in parsed.software] == [("A", "1"), ("A", "2")]


# --- Speichern und Verlauf ---------------------------------------------------------------


def test_first_report_creates_system_without_history(repository: SystemRepository) -> None:
    result = repository.store_report(parse_report(report()))
    assert (result.created, result.changes) == (True, 0)
    system = repository.get_system(result.system_id)
    assert system is not None
    assert system.os_label == "Windows Server 2022 Standard 10.0.20348"
    assert system.ip_addresses == ("192.0.2.10", "2001:db8:1:2::5")
    assert system.software_count == 2
    assert repository.changes(system.id) == []


def test_second_report_replaces_stock_and_records_changes(repository: SystemRepository) -> None:
    first = repository.store_report(parse_report(report()))
    changed = report(
        name="WEB01",
        os={"family": "windows", "name": "Windows Server 2025 Standard", "version": "10.0.26100"},
        software=[
            {"name": "Editor", "version": "1.1"},
            {"name": "Browser", "version": "130.0"},
        ],
    )
    second = repository.store_report(parse_report(changed))
    assert second.system_id == first.system_id
    assert second.created is False
    kinds = {
        (c.kind, c.name, c.old_version, c.new_version) for c in repository.changes(first.system_id)
    }
    assert kinds == {
        (
            CHANGE_OS,
            "Betriebssystem",
            "Windows Server 2022 Standard 10.0.20348 20348",
            "Windows Server 2025 Standard 10.0.26100",
        ),
        (CHANGE_VERSION, "Editor", "1.0", "1.1"),
        (CHANGE_ADDED, "Browser", "", "130.0"),
        (CHANGE_REMOVED, "Agent", "7.2", ""),
    }
    assert [s.name for s in repository.software(first.system_id)] == ["Browser", "Editor"]
    assert repository.count_systems() == 1


def test_same_report_twice_records_nothing(repository: SystemRepository) -> None:
    repository.store_report(parse_report(report()))
    again = repository.store_report(parse_report(report()))
    assert again.changes == 0
    system = repository.get_system(again.system_id)
    assert system is not None
    assert system.report_count == 2


def test_two_versions_side_by_side_are_separate_entries(repository: SystemRepository) -> None:
    repository.store_report(parse_report(report(software=[{"name": "Runtime", "version": "8.0"}])))
    both = [{"name": "Runtime", "version": "8.0"}, {"name": "Runtime", "version": "9.0"}]
    result = repository.store_report(parse_report(report(software=both)))
    changes = repository.changes(result.system_id)
    assert [(c.kind, c.new_version) for c in changes] == [(CHANGE_ADDED, "9.0")]


def test_search_finds_name_address_os_and_software(repository: SystemRepository) -> None:
    repository.store_report(parse_report(report()))
    repository.store_report(
        parse_report(report(name="db01", fqdn="", addresses=[{"ip": "192.0.2.20"}], software=[]))
    )
    assert [s.name for s in repository.list_systems()] == ["db01", "web01"]
    assert [s.name for s in repository.list_systems("192.0.2.2")] == ["db01"]
    assert [s.name for s in repository.list_systems("editor")] == ["web01"]
    assert [s.name for s in repository.list_systems("2022")] == ["db01", "web01"]
    assert repository.list_systems("100%") == []


def test_migration_from_schema_16_keeps_existing_data(tmp_path: Path) -> None:
    # Ohne die Fixture: Sie legt seit 4.0.0 die API-Tokens an und damit die Datenbank.
    path = load_settings(base_env(tmp_path)).database_path
    path.parent.mkdir(parents=True, exist_ok=True)
    stamp = "2026-01-01T00:00:00Z"
    with closing(sqlite3.connect(path)) as conn, conn:
        for script in _MIGRATIONS[:16]:
            for statement in _split_statements(script):
                conn.execute(statement)
        conn.execute("PRAGMA user_version = 16")
        conn.execute(
            "INSERT INTO servers (id, name, applications, created_at, updated_at)"
            " VALUES (7, 'alt', 'P01', ?, ?)",
            (stamp, stamp),
        )
    Database(path).migrate()
    assert Database(path).schema_version() == latest_schema_version() >= 17
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("SELECT name, applications FROM servers").fetchall() == [("alt", "P01")]
        tables = {
            row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
    assert {"systems", "system_addresses", "system_software", "system_changes"} <= tables
    # Seit Schema 19 hat jeder Server des Firewall-Managements ein System (Stammtabelle).
    with closing(sqlite3.connect(path)) as conn:
        systems = conn.execute(
            "SELECT id, name, report_count, inventory, origin FROM systems"
        ).fetchall()
        linked = conn.execute("SELECT system_id FROM servers WHERE id = 7").fetchone()[0]
    assert len(systems) == 1
    system_id, *rest = systems[0]
    assert rest == ["alt", 0, "auto", "firewall"]
    assert linked == system_id
    assert SystemRepository(Database(path)).count_systems() == 1


# --- API ---------------------------------------------------------------------------------


def test_api_takes_a_report_and_lists_systems(client: TestClient) -> None:
    response = client.post(REPORT, headers=AUTH, json=report())
    assert response.status_code == 200
    assert response.json() == {
        "id": 1,
        "name": "web01.firma.example",
        "created": True,
        "changes": 0,
        "software": 2,
    }
    listed = client.get("/api/v1/systems", headers=READ_AUTH)
    assert listed.status_code == 200
    entry = listed.json()[0]
    assert entry["name"] == "web01.firma.example"
    assert entry["addresses"] == ["192.0.2.10/24", "2001:db8:1:2::5/64"]
    assert entry["networks"] == ["192.0.2.0/24", "2001:db8:1:2::/64"]
    assert entry["software_count"] == 2


def test_api_accepts_a_file_with_byte_order_mark(client: TestClient) -> None:
    body = bytes([0xEF, 0xBB, 0xBF]) + json.dumps(report()).encode("utf-8")
    response = client.post(
        REPORT, headers={**AUTH, "Content-Type": "application/json"}, content=body
    )
    assert response.status_code == 200


def test_api_needs_the_full_token(client: TestClient) -> None:
    assert client.post(REPORT, json=report()).status_code == 401
    assert client.post(REPORT, headers=READ_AUTH, json=report()).status_code == 403
    assert client.get("/api/v1/systems").status_code == 401
    assert client.get("/api/v1/systems", headers=READ_AUTH).json() == []


def test_api_rejects_invalid_and_oversized_reports(client: TestClient) -> None:
    bad = client.post(REPORT, headers=AUTH, json=report(name="web 01"))
    assert bad.status_code == 422
    assert "name" in bad.json()["detail"]
    assert client.post(REPORT, headers=AUTH, content=b"{kein json").status_code == 422
    big = client.post(REPORT, headers=AUTH, content=b" " * (1_048_576 + 1))
    assert big.status_code == 413
    assert client.get("/api/v1/systems", headers=READ_AUTH).json() == []


def test_api_is_gone_when_the_app_is_disabled(tmp_path: Path) -> None:
    env = {**base_env(tmp_path), "API_TOKEN": TOKEN, **only_apps("certmanager", "firewall")}
    app = create_app(load_settings_api(env), start_scheduler=False)
    with TestClient(app, base_url="https://portal.example.test") as test_client:
        assert test_client.post(REPORT, headers=AUTH, json=report()).status_code == 404
        login(test_client)
        assert test_client.get("/systems/").status_code == 404


def test_api_overview_lists_the_endpoints(client: TestClient) -> None:
    login(client)
    page = client.get("/api").text
    assert "/systems/report" in page
    assert "Server / Systeme" in page


# --- Oberfläche ---------------------------------------------------------------------------


def test_empty_list_explains_how_data_arrives(client: TestClient) -> None:
    login(client)
    page = client.get("/systems/")
    assert page.status_code == 200
    assert "Noch keine Server erfasst" in page.text
    assert "system-abfrage.ps1" in page.text


def test_list_and_detail_show_the_reported_data(client: TestClient) -> None:
    client.post(REPORT, headers=AUTH, json=report())
    client.post(REPORT, headers=AUTH, json=report(software=[{"name": "Editor", "version": "1.1"}]))
    login(client)
    listing = client.get("/systems/").text
    assert '<a href="/systems/systems/1">web01.firma.example</a>' in listing
    assert "Windows Server 2022 Standard 10.0.20348" in listing
    assert "192.0.2.10/24" in listing
    detail = client.get("/systems/systems/1").text
    assert "<h1>web01.firma.example</h1>" in detail
    assert "Netz 192.0.2.0/24" in detail
    assert "Installierte Anwendungen" in detail
    assert "Version geändert" in detail
    assert "entfernt" in detail
    assert client.get("/systems/systems/99").status_code == 404
    filtered = client.get("/systems/systems/1", params={"q": "gibt-es-nicht"}).text
    assert "Keine Anwendung passt zum Filter." in filtered
    assert (
        client.get("/systems/", params={"q": "editor"}).text.count("web01.firma.example</a>") == 1
    )
    assert "Keine Treffer" in client.get("/systems/", params={"q": "nichts"}).text


def test_lookup_jumps_to_the_system_or_the_search(client: TestClient) -> None:
    client.post(REPORT, headers=AUTH, json=report())
    login(client)
    found = client.get(
        "/systems/lookup", params={"name": "WEB01.FIRMA.EXAMPLE"}, follow_redirects=False
    )
    assert found.headers["location"] == "/systems/systems/1"
    missing = client.get("/systems/lookup", params={"name": "db01"}, follow_redirects=False)
    assert missing.headers["location"] == "/systems/?q=db01"


def test_detail_links_firewall_server_and_certificates(client: TestClient) -> None:
    client.post(REPORT, headers=AUTH, json=report())
    login(client)
    before = client.get("/systems/systems/1").text
    # Dieselbe Meldung für Firewall-Management und Zertifikate.
    assert before.count("Kein Server mit diesem Namen erfasst") == 1
    assert "Kein Zertifikat für diesen Server erfasst" in before
    form = client.get("/systems/servers/new?back=firewall")
    client.post(
        "/systems/servers/new?back=firewall",
        data={
            "name": "Web01.Firma.Example",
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
    after = client.get("/systems/systems/1").text
    assert 'href="/firewall/servers/1"' in after
    assert after.count("Kein Server mit diesem Namen erfasst") == 0


def test_read_only_users_do_not_delete_and_others_need_a_role(
    client: TestClient, settings: Settings
) -> None:
    client.post(REPORT, headers=AUTH, json=report())
    users = Repository(Database(settings.database_path))
    users.create_user("mit", OTHER, ROLE_VIEWER, apps=["systems"])
    users.create_user("ohne", OTHER, ROLE_USER, apps=["firewall"])

    login(client, "ohne", OTHER)
    assert client.get("/systems/", follow_redirects=False).status_code in (303, 403)
    client.post("/logout", data={"csrf_token": csrf_from(client.get("/account").text)})

    login(client, "mit", OTHER)
    detail = client.get("/systems/systems/1")
    assert detail.status_code == 200
    assert "/systems/systems/1/delete" not in detail.text
    assert client.get("/systems/systems/1/delete").status_code == 403
    client.post("/logout", data={"csrf_token": csrf_from(client.get("/account").text)})

    login(client, "admin", TEST_PASSWORD)
    confirm = client.get("/systems/systems/1/delete")
    assert "Server löschen?" in confirm.text
    wrong = client.post("/systems/systems/1/delete", data={"csrf_token": "x"})
    assert wrong.status_code == 403
    done = client.post(
        "/systems/systems/1/delete",
        data={"csrf_token": csrf_from(confirm.text)},
        follow_redirects=False,
    )
    assert done.headers["location"] == "/systems/?msg=deleted"
    assert (
        "Der Server, seine Stammdaten und sein Verlauf wurden gelöscht."
        in client.get(done.headers["location"]).text
    )
    assert client.get("/api/v1/systems", headers=READ_AUTH).json() == []
