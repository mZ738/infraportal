"""Seit 3.2.0: kurzer Lauf (Zustand) zwischen den vollen Abfragen und über die API."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.db import _MIGRATIONS, Database, _split_statements, latest_schema_version
from infraportal.env import ConfigError
from infraportal.integrations import remote
from infraportal.jobs import JOB_STATE
from infraportal.systems import inventory as inv
from infraportal.systems.config import InventorySettings, load_inventory_settings
from infraportal.systems.models import INVENTORY_EXTERN, INVENTORY_NONE
from infraportal.systems.report_parse import ReportError, parse_report, parse_state
from infraportal.systems.repositories import SystemRepository

from ..conftest import login
from .conftest import AUTH, READ_AUTH, REPORT, report
from .test_inventarisierung import ACCOUNT, FQDN, add_system, payload, service

NOW = datetime(2026, 11, 24, 12, 0, tzinfo=UTC)
BS = chr(92)
STATE = "/api/v1/systems/state"


def stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def task(result: str = "0") -> dict:
    return {
        "path": BS + "Sicherung",
        "enabled": True,
        "state": "Ready",
        "last_run": stamp(NOW - timedelta(minutes=20)),
        "last_result": result,
        "next_run": "",
        "missed": "0",
        "account": "S-1-5-18",
    }


def disk(free: int) -> dict:
    return {"name": "C:", "label": "", "filesystem": "NTFS", "size": "1000", "free": str(free)}


@pytest.fixture
def database(tmp_path: Path) -> Database:
    db = Database(tmp_path / "portal.sqlite3")
    db.migrate()
    return db


def test_setting_is_15_minutes_and_rejects_values_below_5() -> None:
    assert load_inventory_settings({}).state_minutes == 15
    assert load_inventory_settings({"INVENTORY_STATE_MINUTES": "0"}).state_minutes == 0
    with pytest.raises(ConfigError, match="INVENTORY_STATE_MINUTES"):
        load_inventory_settings({"INVENTORY_STATE_MINUTES": "3"})


def test_script_gets_only_the_state_argument() -> None:
    script = inv.build_script(("C:" + BS + "Temp",), 90, state=True)
    assert script.endswith("} 'state' | ConvertTo-Json -Depth 6 -Compress".replace(BS, ""))
    assert "Temp" not in script.rsplit("}", 1)[1]
    for needle in (
        '$stateOnly = ($args.Count -gt 0 -and "$($args[0])" -eq "state")',
        "if (-not $stateOnly) { try {",
        "if ($stateOnly) { $keys = @() }",
        '-and "$_" -ne "state"',
    ):
        assert needle in inv.SCRIPT


def test_state_is_parsed_from_the_same_fields_and_ignores_the_rest() -> None:
    state = parse_state(
        report(
            disks=[disk(100)],
            tasks=[task("3")],
            software=[{"name": "egal", "version": "1"}],
        )
    )
    assert (state.name, state.fqdn) == ("web01", "web01.firma.example")
    assert [d.free_bytes for d in state.disks] == [100]
    assert [t.last_result for t in state.tasks] == [3]
    assert state.events is None
    with pytest.raises(ReportError, match="name"):
        parse_state({"name": "10.0.0.5"})


def test_state_replaces_only_what_it_read(database: Database) -> None:
    repository = SystemRepository(database)
    full = report(
        disks=[disk(500)],
        tasks=[task("0")],
        events=[{"time": stamp(NOW - timedelta(days=1)), "id": "41", "source": "Kernel-Power"}],
        software=[{"name": "Editor", "version": "1.0"}],
    )
    system_id = repository.store_report(parse_report(full), now=NOW - timedelta(hours=2)).system_id
    before = repository.get_system(system_id)
    samples = _count(database, "system_disk_samples")

    state = parse_state(report(disks=[disk(40)], tasks=[task("3")]))
    assert repository.store_state(state, now=NOW) == system_id

    after = repository.get_system(system_id)
    assert after.state_checked_at == NOW
    assert [d.free_bytes for d in after.disks] == [40]
    assert [t.last_result for t in repository.tasks(system_id)[system_id]] == [3]
    # Nicht gelesen (events fehlt): bleibt stehen.
    assert [e.event_id for e in repository.restart_events(None, system_id)[system_id]] == [41]
    # Inventar, Zähler, letzte Meldung, Verlauf und Messpunkte bleiben unberührt.
    assert after.software_count == before.software_count == 1
    assert after.last_report_at == before.last_report_at
    assert after.report_count == before.report_count
    assert after.inventory == before.inventory == INVENTORY_EXTERN
    assert _count(database, "system_disk_samples") == samples
    assert _count(database, "system_changes") == 0
    # Unbekanntes System: nichts angelegt.
    other = parse_state(report(name="fremd.firma.example", fqdn="fremd.firma.example"))
    assert repository.store_state(other) is None


def _count(database: Database, table: str) -> int:
    with database.connect() as conn:
        return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]  # noqa: S608


def test_short_run_is_due_between_full_queries_and_keeps_the_inventory_state(
    database: Database,
) -> None:
    system_id = add_system(database)
    calls: list[str] = []

    def full(host: str, settings: InventorySettings) -> remote.Outcome:
        calls.append("voll")
        return remote.Outcome(payload=payload(tasks=[task("0")]))

    def short(host: str, settings: InventorySettings) -> remote.Outcome:
        calls.append("kurz")
        return remote.Outcome(payload=payload(tasks=[task("3")]))

    worker = inv.InventoryService(
        database, ACCOUNT, query=full, state_query=short, resolve=lambda host, port: ["10.0.0.5"]
    )
    # Ohne volle Abfrage kein kurzer Lauf.
    assert worker.run_state_once(now=NOW) == (0, 0)
    assert worker.run_once(now=NOW) == (1, 0)
    # Direkt nach der vollen Abfrage ist nichts fällig, nach 15 Minuten schon.
    assert worker.run_state_once(now=NOW + timedelta(minutes=5)) == (0, 0)
    assert worker.run_state_once(now=NOW + timedelta(minutes=15)) == (1, 0)
    assert worker.run_state_once(now=NOW + timedelta(minutes=20)) == (0, 0)
    assert calls == ["voll", "kurz"]
    repository = SystemRepository(database)
    assert [t.last_result for t in repository.tasks(system_id)[system_id]] == [3]
    assert repository.get_system(system_id).state_checked_at == NOW + timedelta(minutes=15)
    # Der Stand der vollen Abfrage bleibt: Zeitpunkt und Abstand hängen nicht am kurzen Lauf.
    assert worker.states()[system_id].last_check_at == NOW
    assert worker.due(NOW + timedelta(minutes=30)) == []
    with database.connect() as conn:
        row = conn.execute(
            "SELECT ok, summary FROM job_runs WHERE job = ?", (JOB_STATE,)
        ).fetchone()
    assert (row["ok"], row["summary"]) == (1, "1 gelesen, 0 fehlgeschlagen")


def test_failed_short_run_changes_nothing(database: Database) -> None:
    system_id = add_system(database)
    worker = inv.InventoryService(
        database,
        ACCOUNT,
        query=lambda host, settings: remote.Outcome(payload=payload(tasks=[task("0")])),
        state_query=lambda host, settings: remote.Outcome(reason=remote.REASON_TIMEOUT, error="x"),
        resolve=lambda host, port: ["10.0.0.5"],
    )
    worker.run_once(now=NOW)
    assert worker.run_state_once(now=NOW + timedelta(minutes=15)) == (1, 1)
    state = worker.states()[system_id]
    assert not state.failed
    assert state.last_check_at == NOW
    assert SystemRepository(database).get_system(system_id).state_checked_at is None


def test_short_run_is_off_with_zero_and_skips_other_modes(database: Database) -> None:
    system_id = add_system(database)
    ok = lambda host, settings: remote.Outcome(payload=payload())  # noqa: E731
    service(database, ok).run_once(now=NOW)
    later = NOW + timedelta(minutes=30)
    off = InventorySettings(
        enabled=True, username=ACCOUNT.username, password=ACCOUNT.password, state_minutes=0
    )
    assert service(database, ok, off).run_state_once(now=later) == (0, 0)
    SystemRepository(database).set_inventory(system_id, INVENTORY_NONE)
    assert service(database, ok).run_state_once(now=later) == (0, 0)


def test_api_takes_a_short_run_for_a_known_system_only(client: TestClient) -> None:
    unknown = client.post(STATE, json=report(tasks=[task("3")]), headers=AUTH)
    assert unknown.status_code == 422
    assert "System unbekannt" in unknown.json()["detail"]
    assert client.post(REPORT, json=report(tasks=[task("0")]), headers=AUTH).status_code == 200
    answer = client.post(STATE, json=report(tasks=[task("3")], disks=[disk(7)]), headers=AUTH)
    assert answer.status_code == 200
    assert answer.json()["name"] == FQDN
    assert client.post(STATE, json=report(), headers=READ_AUTH).status_code == 403
    assert client.post(STATE, json=report()).status_code == 401
    assert client.post(STATE, content=b"kein json", headers=AUTH).status_code == 422
    login(client)
    page = client.get("/systems/").text
    system_id = int(page.split('href="/systems/systems/')[1].split('"')[0])
    detail = client.get(f"/systems/systems/{system_id}").text
    assert "zuletzt gelesen" in detail
    assert "Rückgabewert 3 des Programms" in detail


def test_migration_from_schema_37_adds_the_column(tmp_path: Path) -> None:
    path = tmp_path / "portal.sqlite3"
    moment = "2026-01-01T00:00:00Z"
    with closing(sqlite3.connect(path)) as conn, conn:
        for script in _MIGRATIONS[:37]:
            for statement in _split_statements(script):
                conn.execute(statement)
        conn.execute("PRAGMA user_version = 37")
        conn.execute(
            "INSERT INTO systems (id, name, first_report_at, last_report_at, report_count)"
            " VALUES (4, 'web01.firma.example', ?, ?, 2)",
            (moment, moment),
        )
    Database(path).migrate()
    assert Database(path).schema_version() == latest_schema_version() >= 38
    assert SystemRepository(Database(path)).get_system(4).state_checked_at is None


def test_collection_script_has_the_state_switch() -> None:
    root = Path(__file__).resolve().parents[2]
    script = (root / "deploy" / "skripte" / "system-abfrage.ps1").read_text(encoding="utf-8-sig")
    for needle in (
        "[switch] $State",
        'if ($State) { $folderArguments = @("state") }',
        '$endpoint = if ($State) { "state" } else { "report" }',
        '$(if ($State) { "zustand" } else { "json" })',
    ):
        assert needle in script
