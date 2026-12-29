"""Monitoring: Alarm, wenn das eigene Backup oder ein anderer Hintergrundlauf scheitert."""

from __future__ import annotations

import asyncio
import contextlib
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal import backup, jobs
from infraportal.config import load_settings
from infraportal.db import Database, to_db_timestamp
from infraportal.monitoring import rules
from infraportal.monitoring.config import MonitoringSettings
from infraportal.web import create_app
from infraportal.web import job_watch as watch

from ..conftest import add_api_token, base_env

TOKEN = "Lese-Token-fuer-Tests-0123456789abcdef"
NOW = datetime.now(UTC).replace(microsecond=0)


@pytest.fixture
def database(tmp_path: Path) -> Database:
    database = Database(tmp_path / "portal.sqlite3")
    database.migrate()
    return database


def record(database: Database, job: str, *results: bool) -> None:
    for ok in results:
        jobs.record_job(database, job, ok=ok, summary="x")


def shift(database: Database, job: str, **ago: timedelta) -> None:
    with database.transaction() as conn:
        for column, value in ago.items():
            conn.execute(
                f"UPDATE job_health SET {column} = ? WHERE job = ?",  # noqa: S608 - Spalte des Tests
                (to_db_timestamp(NOW - value), job),
            )


# --- Zählen ------------------------------------------------------------------------------------


def test_failures_count_in_a_row_and_a_success_ends_them(database: Database) -> None:
    record(database, jobs.JOB_MATURITY, False, False)
    state = jobs.health(database)[jobs.JOB_MATURITY]
    assert (state.failures, state.last_ok_at) == (2, None)
    record(database, jobs.JOB_MATURITY, True)
    state = jobs.health(database)[jobs.JOB_MATURITY]
    assert state.failures == 0
    assert state.last_ok_at is not None
    record(database, jobs.JOB_MATURITY, False)
    state = jobs.health(database)[jobs.JOB_MATURITY]
    assert state.failures == 1
    assert state.last_ok_at is not None


def test_watching_keeps_an_existing_state(database: Database) -> None:
    jobs.watch_job(database, jobs.JOB_BACKUP)
    shift(database, jobs.JOB_BACKUP, since=timedelta(days=9))
    jobs.watch_job(database, jobs.JOB_BACKUP)
    state = jobs.health(database)[jobs.JOB_BACKUP]
    assert state.since == NOW - timedelta(days=9)
    assert (state.failures, state.last_at, state.last_ok_at) == (0, None, None)


def test_an_unreadable_backup_folder_is_recorded(
    database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(_: Path) -> None:
        raise PermissionError("geheimer Pfad")

    monkeypatch.setattr(backup, "newest_backup", refuse)

    async def run() -> None:
        settings = backup.BackupSettings(tmp_path / "backup")
        task = asyncio.create_task(
            backup.run_backup_scheduler(database, tmp_path / "portal.sqlite3", settings)
        )
        for _ in range(200):
            if jobs.last_runs(database):
                break
            await asyncio.sleep(0.02)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    asyncio.run(run())
    run_ = jobs.last_runs(database)[jobs.JOB_BACKUP]
    assert not run_.ok
    assert run_.summary == "Ordner nicht lesbar: PermissionError"
    assert jobs.health(database)[jobs.JOB_BACKUP].failures == 1


# --- Messwerte ---------------------------------------------------------------------------------


@pytest.fixture
def portal(tmp_path: Path):
    def build(**extra: str):
        env = {
            **base_env(tmp_path),
            "MONITORING_CONFIG_DIR": str(tmp_path / "monitoring"),
            "MONITORING_PROMETHEUS_URL": "http://127.0.0.1:1",
            "MONITORING_ALERTMANAGER_URL": "http://127.0.0.1:1",
            "MONITORING_SCRAPE_URL": "http://127.0.0.1:1/api/v1/monitoring/metrics",
            "BACKUP_DIR": str(tmp_path / "backup"),
            **extra,
        }
        settings = load_settings(env)
        client = TestClient(create_app(settings, start_scheduler=False))
        return client, settings

    return build


def series(client: TestClient) -> list[str]:
    reply = client.get("/api/v1/monitoring/metrics", headers={"Authorization": f"Bearer {TOKEN}"})
    assert reply.status_code == 200
    return [
        line
        for line in reply.text.splitlines()
        if line.startswith(("portal_backup_problem", "portal_job_failures"))
    ]


def test_metrics_of_backup_and_jobs(portal) -> None:
    client, settings = portal()
    with client:
        add_api_token(settings.database_path, TOKEN, client="messwerte")
        database = Database(settings.database_path)
        # Frisch installiert oder gerade aktualisiert: nichts bekannt, nichts gemeldet.
        assert series(client) == []
        jobs.watch_job(database, jobs.JOB_BACKUP)
        assert series(client) == []
        shift(database, jobs.JOB_BACKUP, since=timedelta(hours=48))
        assert series(client) == []
        shift(database, jobs.JOB_BACKUP, since=timedelta(hours=50))
        assert series(client) == ['portal_backup_problem{reason="overdue"} 1']
        record(database, jobs.JOB_BACKUP, True)
        assert series(client) == []
        record(database, jobs.JOB_BACKUP, False)
        assert series(client) == ['portal_backup_problem{reason="failed"} 1']
        # Scheitert es weiter, wird daraus überfällig; gemeldet wird nur eins von beiden.
        shift(database, jobs.JOB_BACKUP, last_ok_at=timedelta(hours=50))
        assert series(client) == ['portal_backup_problem{reason="overdue"} 1']
        record(database, jobs.JOB_BACKUP, True)

        record(database, jobs.JOB_MATURITY, False, False, False)
        # Eigener Alarm bzw. Versand an Personen: nicht noch einmal melden.
        for job in (jobs.JOB_VULNERABILITIES, jobs.JOB_AUTOMIC, jobs.JOB_LICENSES, jobs.JOB_WEEKLY):
            record(database, job, False, False, False)
        assert series(client) == [
            'portal_job_failures{job_name="maturity",title="Reifegrad des Tages"} 3'
        ]
        # Läuft der Takt nicht mehr, zählt der alte Fehlschlag nicht ewig.
        shift(database, jobs.JOB_MATURITY, last_at=timedelta(hours=4))
        assert series(client) == []


def test_disabled_runs_report_nothing(portal) -> None:
    client, settings = portal(APPS_DISABLED="systems,software,ticketboard", MONITOR_ENABLED="false")
    with client:
        add_api_token(settings.database_path, TOKEN, client="messwerte")
        database = Database(settings.database_path)
        for job in (
            jobs.JOB_MATURITY,
            jobs.JOB_SOFTWARE,
            jobs.JOB_TICKETBOARD,
            jobs.JOB_MONITORING,
            jobs.JOB_CERTIFICATE_TICKETS,
        ):
            record(database, job, False, False, False)
        assert series(client) == []


def test_overdue_follows_the_interval() -> None:
    assert watch.backup_overdue_after(24) == timedelta(hours=49)
    assert watch.backup_overdue_after(6) == timedelta(hours=13)


# --- Regeln ------------------------------------------------------------------------------------


def test_rules_reach_the_administration_only() -> None:
    inputs = rules.RuleInputs(
        MonitoringSettings(config_dir="x"), "https://portal.example.test", 30, False, False, False
    )
    groups = rules.rule_file(inputs)["groups"]
    assert isinstance(groups, list)
    found = {rule["alert"]: rule for group in groups for rule in group["rules"]}
    levels = {
        rules.BACKUP_FAILED: "warning",
        rules.BACKUP_OVERDUE: "critical",
        rules.JOB_FAILING: "warning",
    }
    for name, level in levels.items():
        assert found[name]["labels"]["severity"] == level
        assert "bereich" not in found[name]["labels"]
        assert found[name]["annotations"]["url"] == "https://portal.example.test/info#laeufe"
