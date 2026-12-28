"""Seit 3.13.0: Anwendung „SAP“ - Bericht prüfen, speichern, bewerten, Seiten, Rechte, API."""

from __future__ import annotations

import copy
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import Settings
from infraportal.db import Database
from infraportal.env import ConfigError
from infraportal.repository import ROLE_USER, ROLE_VIEWER, Repository
from infraportal.sap.config import SapSettings
from infraportal.sap.models import LEVEL_BAD, LEVEL_OK, LEVEL_STALE, LEVEL_WARN
from infraportal.sap.report import ReportError, parse_report
from infraportal.sap.repository import SapRepository
from infraportal.sap.web.common import match_servers
from infraportal.teams import parse_rules
from infraportal.web import create_app

from ..conftest import base_env, csrf_from, load_settings_api, login

TOKEN = "t" * 40
READ = "r" * 40
AUTH = {"Authorization": f"Bearer {TOKEN}"}
READ_AUTH = {"Authorization": f"Bearer {READ}"}
OTHER = "Ein-anderes-Passwort-2026!"
NOW = datetime(2026, 11, 25, 10, 0, tzinfo=UTC)
AFTER = SapSettings()
PAGES = ("/sap/", "/sap/alerts", "/sap/reports", "/sap/systems.csv")


def stamp(value: datetime) -> str:
    return value.strftime("%Y-%m-%d %H:%M:%S")


def database(
    label: str = "H01-System", kind: str = "system", at: datetime = NOW, **queries: dict
) -> dict:
    """Eine gesunde Datenbank, wie das Skript sie meldet; ``queries`` ersetzt einzelne.

    ``at`` ist der Zeitpunkt des Berichts: Das Voll-Backup endete neun Stunden davor, das
    Log-Backup eine Viertelstunde davor."""
    name = "SYSTEMDB" if kind == "system" else "H01"
    data, log = stamp(at - timedelta(hours=9)), stamp(at - timedelta(minutes=15))
    found = {
        "identity": {"rows": [["H01", name, "hana01.firma.example", "2.00.076.00", "864000"]]},
        "databases": {"rows": [["SYSTEMDB", "YES"], ["H01", "YES"]]},
        "replication": {"rows": [["ACTIVE", "3"]]},
        "blocked": {"rows": [["0"]]},
        "locks": {"rows": [["0"]]},
        "backups": {
            "rows": [
                ["complete data backup", data, "successful"],
                ["log backup", log, "successful"],
            ]
        },
        "backup_success": {"rows": [["complete data backup", data], ["log backup", log]]},
        "services": {
            "rows": [
                ["hana01", "30001", "nameserver", "YES"],
                ["hana01", "30003", "indexserver", "YES"],
            ]
        },
        "license": {"rows": [["SAP-HANA", "", "TRUE", "TRUE", "FALSE"]]},
        "replication_details": {"rows": [["SITE2", "hana02", "SYNC", "ACTIVE", ""]]},
    }
    if kind == "system":
        found["alerts"] = {"rows": []}
        found["checkers"] = {"rows": [["Idle", "120"], ["Inactive", "8"]]}
    found.update(queries)
    return {
        "label": label,
        "sid": "H01",
        "kind": kind,
        "method": "hdbsql",
        "duration_seconds": 1.5,
        "queries": found,
    }


def live(*changes: dict) -> dict:
    """Bericht mit Zeiten von jetzt, für Seiten und API (die mit der echten Uhr rechnen)."""
    now = datetime.now(UTC)
    first = database(at=now)
    first["queries"].update(changes[0] if changes else {})
    return report(first, database("H01-Tenant", "tenant", at=now))


def report(*databases: dict) -> dict:
    return {
        "collector": "verwaltung01.firma.example",
        "script_version": "1",
        "databases": list(databases) or [database(), database("H01-Tenant", "tenant")],
    }


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return load_settings_api({**base_env(tmp_path), "API_TOKEN": TOKEN, "API_READ_TOKEN": READ})


@pytest.fixture
def repository(settings: Settings) -> SapRepository:
    store = Database(settings.database_path)
    store.migrate()
    return SapRepository(store)


@pytest.fixture
def client(settings: Settings):
    app = create_app(settings, start_scheduler=False)
    with TestClient(app, base_url="https://portal.example.test") as test_client:
        yield test_client


def as_admin(client: TestClient) -> str:
    assert login(client).status_code == 303
    return csrf_from(client.get("/account").text)


def as_user(client: TestClient, settings: Settings, name: str, role: str, apps: list[str]) -> str:
    store = Database(settings.database_path)
    store.migrate()
    Repository(store).create_user(name, OTHER, role, apps=apps)
    assert login(client, name, OTHER).status_code == 303
    return csrf_from(client.get("/account").text)


# --- Bericht prüfen ---------------------------------------------------------------------------


def test_report_is_parsed() -> None:
    parsed = parse_report(report())
    assert parsed.collector == "verwaltung01.firma.example"
    assert [(d.sid, d.kind, d.label, d.reachable) for d in parsed.databases] == [
        ("H01", "system", "H01-System", True),
        ("H01", "tenant", "H01-Tenant", True),
    ]
    assert parsed.databases[0].rows["replication"] == (("ACTIVE", "3"),)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda r: r.update(collector="kein name!"), "collector"),
        (lambda r: r.update(databases=[]), "databases"),
        (lambda r: r["databases"][0].update(sid="h01"), "sid"),
        (lambda r: r["databases"][0].update(sid="1AB"), "sid"),
        (lambda r: r["databases"][0].update(kind="other"), "kind"),
        (lambda r: r["databases"][0].update(label="../x"), "label"),
        (lambda r: r["databases"][0].update(queries=[]), "queries"),
        (lambda r: r["databases"][0]["queries"].pop("identity"), "identity"),
        (lambda r: r["databases"][0]["queries"].update(blocked={"rows": [["1", "2"]]}), "1 Werte"),
        (lambda r: r["databases"][0]["queries"].update(blocked={"rows": [[1]]}), "Text"),
        (lambda r: r["databases"][0]["queries"].update(blocked={"rows": "x"}), "Liste"),
        (lambda r: r["databases"][1].update(label="h01-system"), "derselben sid"),
        (
            lambda r: r["databases"][0]["queries"]["identity"]["rows"].append(["a"] * 5),
            "genau eine",
        ),
    ],
)
def test_report_names_the_wrong_field(change, message: str) -> None:
    payload = report()
    change(payload)
    with pytest.raises(ReportError, match=message):
        parse_report(payload)


def test_report_tolerates_unknown_queries_and_cleans_text() -> None:
    payload = report(database(neu={"rows": [["x"]]}))
    payload["databases"][0]["queries"]["alerts"] = {
        "rows": [
            ["2026-11-25 09:00:00", "hana01", "Name\x00", "Zeile1\nZeile2" + "x" * 5000, "3", ""]
        ]
    }
    parsed = parse_report(payload).databases[0]
    assert "neu" not in parsed.rows
    name, details = parsed.rows["alerts"][0][2], parsed.rows["alerts"][0][3]
    assert name == "Name "
    assert details.startswith("Zeile1\nZeile2")
    assert len(details) == 2000


# --- Speichern und bewerten --------------------------------------------------------------------


def test_healthy_databases_are_ok(repository: SapRepository) -> None:
    assert repository.store(parse_report(report()), NOW) == 2
    system = repository.system("H01")
    assert system is not None
    assert [d.kind for d in system.databases] == ["system", "tenant"]
    first = system.databases[0]
    assert (first.db_name, first.host, first.version) == (
        "SYSTEMDB",
        "hana01.firma.example",
        "2.00.076.00",
    )
    assert first.started_at == NOW - timedelta(days=10)
    assert first.active == "YES"
    assert first.replication == (("ACTIVE", 3),)
    assert (first.blocked, first.locks) == (0, 0)
    assert [b.entry_type for b in first.backups] == ["complete data backup", "log backup"]
    assert first.backups[0].started_at == datetime(2026, 11, 25, 1, 0, tzinfo=UTC)
    assert system.level(NOW, AFTER) == LEVEL_OK
    assert not first.problems(NOW, AFTER)
    assert system.hosts == ["hana01.firma.example"]


def test_problems_are_rated(repository: SapRepository) -> None:
    system_db = database(
        replication={"rows": [["ACTIVE", "2"], ["ERROR", "1"]]},
        blocked={"rows": [["2"]]},
        backups={"rows": [["log backup", "2026-11-25 09:45:00", "failed"]]},
        alerts={
            "rows": [
                [
                    "2026-11-25 08:00:00",
                    "hana01",
                    "Plattenplatz",
                    "Volume voll",
                    "4",
                    "Platz schaffen",
                ],
                ["2026-11-25 09:00:00", "hana01", "Lizenz", "läuft ab", "2", ""],
            ]
        },
    )
    tenant = database(
        "H01-Tenant",
        "tenant",
        replication={"rows": [["SYNCING", "1"]]},
        locks={"error": "hdbsql Rückgabewert 3, SQL-Fehler 258"},
        backups={"rows": [["complete data backup", "2026-11-25 09:55:00", "running"]]},
    )
    repository.store(parse_report(report(system_db, tenant)), NOW)
    system = repository.system("H01")
    first, second = system.databases
    levels = {c.title: c.level for c in first.checks(NOW, AFTER)}
    assert levels == {
        "Verbindung": LEVEL_OK,
        "DB aktiv": LEVEL_OK,
        "Dienste": LEVEL_OK,
        "Replikation": LEVEL_BAD,
        "Blockierte Transaktionen über 60 s": LEVEL_BAD,
        "Tabellensperren über 60 s": LEVEL_OK,
        "Backups": LEVEL_BAD,
        "Alter der Backups": LEVEL_OK,
        "Lizenz": LEVEL_OK,
        "Meldungen": LEVEL_BAD,
        "Prüfer des Statistikdienstes": LEVEL_OK,
    }
    assert first.level(NOW, AFTER) == LEVEL_BAD
    assert [a.rating_title for a in first.alerts] == ["Hoch", "Niedrig"]
    warn = {c.title: (c.level, c.text) for c in second.checks(NOW, AFTER)}
    assert warn["Replikation"] == (LEVEL_WARN, "SYNCING (1)")
    assert warn["Backups"][0] == LEVEL_WARN
    assert warn["Tabellensperren über 60 s"] == (
        LEVEL_WARN,
        "Abfrage gescheitert: hdbsql Rückgabewert 3, SQL-Fehler 258",
    )
    assert "Meldungen" not in warn
    assert second.level(NOW, AFTER) == LEVEL_WARN
    assert system.level(NOW, AFTER) == LEVEL_BAD
    assert [(a.sid, a.name) for a in repository.alerts()] == [
        ("H01", "Plattenplatz"),
        ("H01", "Lizenz"),
    ]


def test_inactive_database_and_missing_replication(repository: SapRepository) -> None:
    tenant = database(
        "H01-Tenant",
        "tenant",
        databases={"rows": [["H01", "NO"]]},
        replication={"rows": []},
        backups={"rows": []},
        backup_success={"rows": []},
    )
    repository.store(parse_report(report(tenant)), NOW)
    found = repository.system("H01").databases[0]
    levels = {c.title: (c.level, c.text) for c in found.checks(NOW, AFTER)}
    assert levels["DB aktiv"] == (LEVEL_BAD, "NO")
    assert levels["Replikation"] == ("none", "keine eingerichtet")
    assert levels["Backups"] == (LEVEL_WARN, "kein Eintrag im Backup-Katalog")
    assert found.level(NOW, AFTER) == LEVEL_BAD


def test_unreachable_keeps_identity_and_old_lists(repository: SapRepository) -> None:
    repository.store(parse_report(report()), NOW)
    down = database(identity={"error": "keine Verbindung (SQL-Fehler -10709)"})
    for name in list(down["queries"]):
        if name != "identity":
            down["queries"].pop(name)
    repository.store(parse_report(report(down)), NOW + timedelta(minutes=5))
    found = repository.system("H01").databases[0]
    assert not found.reachable
    assert found.reached_at == NOW
    assert (found.host, found.version) == ("hana01.firma.example", "2.00.076.00")
    assert (found.active, found.blocked, found.replication) == ("", None, ())
    assert len(found.backups) == 2
    assert [(c.level, c.text) for c in found.checks(NOW, AFTER)] == [
        (LEVEL_BAD, "nicht erreichbar (keine Verbindung (SQL-Fehler -10709))")
    ]
    reports = repository.reports()
    assert [(r.databases, r.unreachable) for r in reports] == [(1, 1), (2, 0)]
    # Der Tenant kam im zweiten Bericht nicht vor: Sein Stand bleibt und wird später veraltet.
    tenant = repository.system("H01").databases[1]
    assert tenant.level(NOW + timedelta(minutes=5), AFTER) == LEVEL_OK
    assert tenant.level(NOW + timedelta(minutes=16), AFTER) == LEVEL_STALE


def test_a_failed_query_keeps_the_last_list(repository: SapRepository) -> None:
    repository.store(parse_report(report()), NOW)
    again = database(backups={"error": "Zeitgrenze von 30 s überschritten"})
    repository.store(parse_report(report(again)), NOW + timedelta(minutes=5))
    found = repository.system("H01").databases[0]
    assert len(found.backups) == 2
    assert found.failed_queries == [("Backups", "Zeitgrenze von 30 s überschritten")]


def checks_of(repository: SapRepository, rules: SapSettings = AFTER, **queries: dict) -> dict:
    repository.store(parse_report(report(database(**queries))), NOW)
    found = repository.system("H01").databases[0]
    return {c.title: (c.level, c.text) for c in found.checks(NOW, rules)}


def test_services_that_are_down_are_named(repository: SapRepository) -> None:
    rows = [
        ["hana01", "30001", "nameserver", "YES"],
        ["hana01", "30003", "indexserver", "NO"],
        ["hana01", "30007", "xsengine", "STARTING"],
    ]
    found = checks_of(repository, services={"rows": rows})
    assert found["Dienste"] == (LEVEL_BAD, "nicht aktiv: indexserver, xsengine (STARTING)")
    found = checks_of(repository, services={"rows": rows[::2]})
    assert found["Dienste"] == (LEVEL_WARN, "xsengine (STARTING)")
    found = checks_of(repository, services={"error": "SQL-Fehler 258"})
    assert found["Dienste"] == (LEVEL_WARN, "Abfrage gescheitert: SQL-Fehler 258")


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        (["SAP-HANA", "", "TRUE", "TRUE", "FALSE"], (LEVEL_OK, "SAP-HANA: unbefristet")),
        (
            ["SAP-HANA", "2027-06-30 00:00:00", "TRUE", "TRUE", "FALSE"],
            (LEVEL_OK, "SAP-HANA: gültig bis 30.06.2027"),
        ),
        (
            ["SAP-HANA", "2026-12-10 00:00:00", "TRUE", "TRUE", "FALSE"],
            (LEVEL_WARN, "SAP-HANA: läuft ab am 10.12.2026 (in 14 Tagen)"),
        ),
        (
            ["SAP-HANA", "2026-11-20 00:00:00", "TRUE", "TRUE", "FALSE"],
            (LEVEL_BAD, "SAP-HANA: abgelaufen am 20.11.2026"),
        ),
        (["SAP-HANA", "", "TRUE", "FALSE", "FALSE"], (LEVEL_BAD, "SAP-HANA: ungültig")),
        (
            ["SAP-HANA", "", "TRUE", "TRUE", "TRUE"],
            (LEVEL_BAD, "SAP-HANA: System gesperrt (Lockdown)"),
        ),
        (
            ["SAP-HANA", "2027-06-30 00:00:00", "FALSE", "TRUE", "FALSE"],
            (LEVEL_WARN, "SAP-HANA: temporäre Lizenz, gültig bis 30.06.2027"),
        ),
    ],
)
def test_license_is_rated(repository: SapRepository, row: list[str], expected) -> None:
    assert checks_of(repository, license={"rows": [row]})["Lizenz"] == expected


def test_license_warning_can_be_switched_off(repository: SapRepository) -> None:
    row = ["SAP-HANA", "2026-12-10 00:00:00", "TRUE", "TRUE", "FALSE"]
    found = checks_of(repository, SapSettings(license_warn_days=0), license={"rows": [row]})
    assert found["Lizenz"][0] == LEVEL_OK


def test_backup_age_is_rated(repository: SapRepository) -> None:
    old = {
        "rows": [
            ["complete data backup", "2026-11-23 01:00:00"],
            ["incremental data backup", "2026-11-24 07:00:00"],
            ["log backup", "2026-11-25 08:30:00"],
        ]
    }
    found = checks_of(repository, backup_success=old)
    assert found["Alter der Backups"] == (LEVEL_BAD, "Daten vor 27 Stunden, Log vor 90 Minuten")
    relaxed = SapSettings(backup_data_max_hours=48, backup_log_max_minutes=0)
    assert checks_of(repository, relaxed, backup_success=old)["Alter der Backups"] == (
        LEVEL_OK,
        "Daten vor 27 Stunden",
    )
    off = SapSettings(backup_data_max_hours=0, backup_log_max_minutes=0)
    assert "Alter der Backups" not in checks_of(repository, off, backup_success=old)
    none = checks_of(repository, backup_success={"rows": [["log backup", "2026-11-25 09:59:00"]]})
    assert none["Alter der Backups"] == (
        LEVEL_BAD,
        "kein erfolgreiches Daten-Backup, Log vor 1 Minuten",
    )
    # Der Zustand des letzten Laufs bleibt daneben stehen.
    backups = repository.system("H01").databases[0].backups
    assert [(b.entry_type, b.state, b.last_success_at is not None) for b in backups] == [
        ("complete data backup", "successful", False),
        ("log backup", "successful", True),
    ]


def test_disabled_checkers_and_replication_reason(repository: SapRepository) -> None:
    found = checks_of(
        repository,
        checkers={"rows": [["Idle", "120"], ["Disabled", "2"]]},
        replication={"rows": [["ERROR", "1"]]},
        replication_details={
            "rows": [["SITE2", "hana02", "SYNC", "ERROR", "Communication channel closed"]]
        },
    )
    assert found["Prüfer des Statistikdienstes"] == (
        LEVEL_WARN,
        "2 abgeschaltet: Idle (120), Disabled (2)",
    )
    assert found["Replikation"] == (LEVEL_BAD, "ERROR (1): Communication channel closed")


def test_tenants_without_a_report_are_listed(repository: SapRepository) -> None:
    names = {"rows": [["SYSTEMDB", "YES"], ["H01", "YES"], ["H02", "NO"]]}
    repository.store(
        parse_report(report(database(databases=names), database("H01-Tenant", "tenant"))), NOW
    )
    assert repository.system("H01").unlisted_tenants == [("H02", "NO")]


def test_edit_and_delete(repository: SapRepository) -> None:
    repository.store(parse_report(report()), NOW)
    assert repository.update_system("H01", "ERP " + "x" * 300, "Produktion", "Team A")
    system = repository.system("H01")
    assert len(system.description) == 200
    assert system.environment == "Produktion"
    assert not repository.update_system("X99", "a", "b", "c")
    assert repository.delete_system("H01")
    assert repository.systems() == []
    assert not repository.delete_system("H01")


def test_servers_match_by_full_then_unique_short_name() -> None:
    refs = [
        (1, "hana01.firma.example", "hana01.firma.example"),
        (2, "hana02", ""),
        (3, "dup.a.example", ""),
        (4, "dup.b.example", ""),
    ]
    hosts = {"hana01.firma.example", "hana02.firma.example", "dup", "fremd"}
    assert match_servers(hosts, refs) == {"hana01.firma.example": 1, "hana02.firma.example": 2}


# --- API ---------------------------------------------------------------------------------------


def test_api_takes_a_report_and_lists_databases(client: TestClient) -> None:
    answer = client.post("/api/v1/sap/report", json=live(), headers=AUTH)
    assert answer.status_code == 200, answer.text
    assert answer.json() == {"stored": 2, "interval_minutes": 5}
    rows = client.get("/api/v1/sap/databases", headers=READ_AUTH).json()
    assert [(r["sid"], r["kind"], r["level"], r["open_alerts"]) for r in rows] == [
        ("H01", "system", "ok", 0),
        ("H01", "tenant", "ok", 0),
    ]
    assert rows[0]["problems"] == []


def test_api_refuses_bad_reports_and_tokens(client: TestClient) -> None:
    assert client.post("/api/v1/sap/report", json=report()).status_code == 401
    assert client.post("/api/v1/sap/report", json=report(), headers=READ_AUTH).status_code == 403
    bad = copy.deepcopy(report())
    bad["databases"][0]["sid"] = "zu lang"
    answer = client.post("/api/v1/sap/report", json=bad, headers=AUTH)
    assert answer.status_code == 422
    assert "sid" in answer.json()["detail"]
    assert client.post("/api/v1/sap/report", content=b"{", headers=AUTH).status_code == 422
    huge = b" " * (2 * 1024 * 1024 + 1)
    assert client.post("/api/v1/sap/report", content=huge, headers=AUTH).status_code == 413
    assert client.get("/api/v1/sap/databases").status_code == 401


def test_api_is_gone_without_the_app(tmp_path: Path) -> None:
    env = {**base_env(tmp_path), "API_TOKEN": TOKEN, "APPS_DISABLED": "sap"}
    app = create_app(load_settings_api(env), start_scheduler=False)
    with TestClient(app, base_url="https://portal.example.test") as test_client:
        assert (
            test_client.post("/api/v1/sap/report", json=report(), headers=AUTH).status_code == 404
        )
        login(test_client)
        assert test_client.get("/sap/").status_code == 404


# --- Seiten ------------------------------------------------------------------------------------


def test_pages_need_a_session(client: TestClient) -> None:
    for path in PAGES:
        answer = client.get(path, follow_redirects=False)
        assert answer.status_code in (303, 307), path
        assert "/login" in answer.headers["location"], path


def test_pages_render_without_data(client: TestClient) -> None:
    as_admin(client)
    for path in PAGES:
        assert client.get(path).status_code == 200, path
    assert "Noch kein Bericht" in client.get("/sap/").text
    assert client.get("/sap/systems/H01").status_code == 404
    assert client.get("/sap/systems/nicht-gut").status_code == 404


def test_overview_and_system_page(client: TestClient) -> None:
    bad = {
        "blocked": {"rows": [["2"]]},
        "alerts": {
            "rows": [["2026-11-25 08:00:00", "hana01", "Plattenplatz", "<b>voll</b>", "4", ""]]
        },
        "databases": {"rows": [["SYSTEMDB", "YES"], ["H01", "YES"], ["H02", "NO"]]},
    }
    client.post("/api/v1/sap/report", json=live(bad), headers=AUTH)
    as_admin(client)
    page = client.get("/sap/").text
    assert 'href="/sap/systems/H01"' in page
    assert "Blockierte Transaktionen über 60 s: 2" in page
    assert '<span class="pill lv-bad">Fehler</span>' in page
    assert '<span class="pill lv-ok">in Ordnung</span>' in page
    assert "Kein SAP-System passt" in client.get("/sap/?q=gibtesnicht").text
    assert 'systems/H01"' in client.get("/sap/?only=problem&q=hana01").text
    detail = client.get("/sap/systems/H01").text
    assert "System-DB" in detail
    assert "Tenant" in detail
    assert "complete data backup" in detail
    assert "Plattenplatz" in detail
    assert "&lt;b&gt;voll&lt;/b&gt;" in detail
    assert "<b>voll</b>" not in detail
    assert "(10 Tage)" in detail
    for text in ("indexserver", "SITE2", "Zuletzt erfolgreich", "Tenants ohne Bericht", "H02"):
        assert text in detail, text
    alerts = client.get("/sap/alerts?level=bad&sid=H01").text
    assert "Plattenplatz" in alerts
    assert "Plattenplatz" not in client.get("/sap/alerts?level=warn").text
    assert "verwaltung01.firma.example" in client.get("/sap/reports").text
    export = client.get("/sap/systems.csv")
    assert export.status_code == 200
    assert "H01-Tenant" in export.text
    assert "Blockierte Transaktionen" in export.text


def test_stale_state_is_shown(client: TestClient, settings: Settings) -> None:
    store = Database(settings.database_path)
    store.migrate()
    SapRepository(store).store(parse_report(report()), datetime.now(UTC) - timedelta(hours=2))
    as_admin(client)
    assert '<span class="pill lv-stale">veraltet</span>' in client.get("/sap/").text
    assert "Die Werte unten sind der letzte bekannte Stand." in client.get("/sap/systems/H01").text


def test_host_links_to_the_server_page(client: TestClient) -> None:
    client.post("/api/v1/sap/report", json=live(), headers=AUTH)
    client.post(
        "/api/v1/systems/report",
        json={"name": "hana01.firma.example", "fqdn": "hana01.firma.example", "os_family": "linux"},
        headers=AUTH,
    )
    as_admin(client)
    assert 'class="cross-link" href="/systems/systems/' in client.get("/sap/systems/H01").text


def test_edit_and_delete_need_the_write_role(client: TestClient, settings: Settings) -> None:
    client.post("/api/v1/sap/report", json=report(), headers=AUTH)
    token = as_user(client, settings, "liest", ROLE_VIEWER, ["sap"])
    assert "Angaben" not in client.get("/sap/systems/H01").text
    data = {"csrf_token": token, "description": "ERP", "environment": "Test", "team": "Team A"}
    assert client.post("/sap/systems/H01/edit", data=data).status_code == 403
    assert client.post("/sap/systems/H01/delete", data=data).status_code == 403
    client.post("/logout", data={"csrf_token": token})
    token = as_user(client, settings, "schreibt", ROLE_USER, ["sap"])
    data["csrf_token"] = token
    assert client.post("/sap/systems/H01/edit", data={**data, "csrf_token": "x"}).status_code == 403
    done = client.post("/sap/systems/H01/edit", data=data, follow_redirects=False)
    assert done.status_code == 303
    page = client.get("/sap/systems/H01?msg=saved").text
    assert "Gespeichert." in page
    assert 'value="ERP"' in page
    assert ">Test<" in page
    assert client.post("/sap/systems/X99/edit", data=data).status_code == 404
    gone = client.post("/sap/systems/H01/delete", data=data, follow_redirects=False)
    assert gone.headers["location"] == "/sap/?msg=deleted"
    assert client.get("/sap/systems/H01").status_code == 404


def test_other_users_do_not_see_the_app(client: TestClient, settings: Settings) -> None:
    as_user(client, settings, "fremd", ROLE_USER, ["software"])
    assert client.get("/sap/", follow_redirects=False).status_code in (403, 404)


# --- Sachgebiet (seit 3.45.0) -------------------------------------------------------------------


def test_new_systems_get_their_team_by_rule_and_keep_it(repository: SapRepository) -> None:
    rules = parse_rules(["X* = Fremd", "H* = Team A"])
    repository.store(parse_report(report()), NOW, rules)
    assert repository.system("H01").team == "Team A"
    # Spätere Berichte und andere Regeln ändern das Sachgebiet nicht.
    repository.store(parse_report(report()), NOW, parse_rules(["* = Anders"]))
    assert repository.system("H01").team == "Team A"
    assert repository.update_system("H01", "", "", "")
    assert repository.apply_team_rules(parse_rules(["h0* = Finanzen"])) == 1
    assert repository.system("H01").team == "Finanzen"
    assert repository.apply_team_rules(parse_rules(["* = Anders"])) == 0


def test_rules_come_from_the_settings_and_the_form_requires_a_team(tmp_path: Path) -> None:
    env = {**base_env(tmp_path), "API_TOKEN": TOKEN, "SAP_TEAM_RULES": "H* = Team A"}
    with TestClient(
        create_app(load_settings_api(env), start_scheduler=False),
        base_url="https://portal.example.test",
    ) as client:
        client.post("/api/v1/sap/report", json=report(), headers=AUTH)
        token = as_admin(client)
        page = client.get("/sap/systems/H01").text
        assert "Sachgebiet: Team A" in page
        assert 'id="field-team"' in page
        refused = client.post(
            "/sap/systems/H01/edit",
            data={"csrf_token": token, "description": "ERP", "environment": "", "team": ""},
        )
        assert refused.status_code == 400
        assert "Bitte das Sachgebiet angeben." in refused.text
        assert 'value="ERP"' in refused.text
    with pytest.raises(ConfigError, match="SAP_TEAM_RULES: Zeile 1"):
        load_settings_api({**base_env(tmp_path), "SAP_TEAM_RULES": "kein Gleichheitszeichen"})


def test_system_page_has_tabs_by_topic(client: TestClient, settings: Settings) -> None:
    """Reiter nach Thema statt eines Kastens je Datenbank."""
    client.post("/api/v1/sap/report", json=live(), headers=AUTH)
    token = as_admin(client)
    page = client.get("/sap/systems/H01").text
    keys = ["uebersicht", "dienste", "backups", "meldungen", "angaben"]
    positions = [page.index(f'<a id="tab-{key}" href="#{key}"') for key in keys]
    assert positions == sorted(positions)
    for key in keys:
        assert f'<div class="tab-panel" id="{key}" data-tab-panel>' in page
    # Vorn die Übersicht; was das System nicht meldet, hat keinen Reiter.
    assert 'href="#uebersicht" data-tab-selected' in page
    assert page.count("data-tab-selected") == 1
    for missing in ("abap", "speicher", "zertifikate"):
        assert f'id="tab-{missing}"' not in page
    assert 'href="#meldungen">Meldungen <span class="tab-count">0</span>' in page
    assert "/-/static/tabs.js" in page
    # Das Formular steht im Raster; nach dem Speichern und bei einem Fehler ist sein Reiter offen.
    assert '<div class="actions form-bar"><button type="submit" class="button primary">' in page
    assert 'href="#angaben" data-tab-selected' in client.get("/sap/systems/H01?msg=saved").text
    data = {"csrf_token": token, "description": "ERP", "environment": "Test", "team": ""}
    bad = client.post("/sap/systems/H01/edit", data=data)
    assert bad.status_code == 400
    assert 'href="#angaben" data-tab-selected' in bad.text
    assert bad.text.count("data-tab-selected") == 1
    client.post("/logout", data={"csrf_token": token})
    as_user(client, settings, "liest", ROLE_VIEWER, ["sap"])
    viewer = client.get("/sap/systems/H01").text
    assert 'id="tab-angaben"' not in viewer
    assert 'id="angaben"' not in viewer
