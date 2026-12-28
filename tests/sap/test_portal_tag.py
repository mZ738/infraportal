"""Verlauf der Jobs und Tagescheck zählen je Tag in der Zeitzone des Portals."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from infraportal.config import Settings
from infraportal.db import Database
from infraportal.sap.report import parse_report
from infraportal.sap.repository import KEEP_JOB_DAYS, SapRepository

from .test_sap import database, report, settings  # noqa: F401
from .test_sap_345 import RULES, v2

BERLIN = ZoneInfo("Europe/Berlin")
JUST_AFTER_MIDNIGHT = datetime(2026, 12, 6, 23, 30, tzinfo=UTC)
"""In Europe/Berlin der 07.12.2026, 0:30 Uhr."""


def stored(settings: Settings, **zone: ZoneInfo) -> SapRepository:  # noqa: F811
    store = Database(settings.database_path)
    store.migrate()
    repository = SapRepository(store, **zone)
    at = JUST_AFTER_MIDNIGHT
    repository.store(parse_report(report(database(at=at), v2(at=at))), at)
    return repository


def days(repository: SapRepository) -> list[str]:
    (system,) = repository.systems()
    return [day.day for day in repository.job_history(system.id, "2026-01-01")]


def test_job_history_counts_under_the_day_of_the_portal(settings: Settings) -> None:  # noqa: F811
    repository = stored(settings, zone=BERLIN)
    assert repository.job_day(JUST_AFTER_MIDNIGHT).isoformat() == "2026-12-07"
    assert days(repository) == ["2026-12-07"]


def test_without_zone_the_day_stays_utc(settings: Settings) -> None:  # noqa: F811
    assert days(stored(settings)) == ["2026-12-06"]


def test_days_stored_earlier_stay_and_cleanup_follows_the_portal(
    settings: Settings,  # noqa: F811
) -> None:
    """Ein früher (in UTC) gespeicherter Tag bleibt stehen; aufgeräumt wird ab dem Portal-Tag."""
    repository = stored(settings, zone=BERLIN)
    (system,) = repository.systems()
    kept = (datetime(2026, 12, 7) - timedelta(days=KEEP_JOB_DAYS)).date().isoformat()
    gone = (datetime(2026, 12, 6) - timedelta(days=KEEP_JOB_DAYS)).date().isoformat()
    with repository.database.connect() as connection:
        connection.executemany(
            "INSERT INTO sap_jobs_daily (system_id, client, day, status, count)"
            " VALUES (?, '100', ?, 'F', 1)",
            [(system.id, kept), (system.id, gone), (system.id, "2026-12-06")],
        )
    later = JUST_AFTER_MIDNIGHT + timedelta(minutes=15)
    repository.store(parse_report(report(database(at=later), v2(at=later))), later)
    assert days(repository) == ["2026-12-07", "2026-12-06", kept]


def test_daily_check_counts_under_the_day_of_the_portal(settings: Settings) -> None:  # noqa: F811
    repository = stored(settings, zone=BERLIN)
    (system,) = repository.systems()
    repository.record_day([system.sid], RULES, JUST_AFTER_MIDNIGHT)
    assert list(repository.days("2026-01-01")[system.id]) == ["2026-12-07"]


def test_daily_check_without_zone_stays_utc(settings: Settings) -> None:  # noqa: F811
    repository = stored(settings)
    (system,) = repository.systems()
    repository.record_day([system.sid], RULES, JUST_AFTER_MIDNIGHT)
    assert list(repository.days("2026-01-01")[system.id]) == ["2026-12-06"]
