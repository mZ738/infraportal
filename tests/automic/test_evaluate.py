"""Seit 3.40.0: Was Automic meldet - Fehler, Hänger, gelernter Takt, Stille."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from infraportal.automic.client import parse_run
from infraportal.automic.evaluate import (
    absent_jobs,
    evaluate,
    failed_runs,
    overdue_runs,
    rhythm,
)
from infraportal.automic.repository import AutomicRepository, Run
from infraportal.db import Database

from .fake import NOW, SETTINGS, row


def run(*args: object, **kwargs: object) -> Run:
    raw = parse_run(row(*args, **kwargs))  # type: ignore[arg-type]
    return Run(**{**raw.__dict__})


def open_run(run_id: int, name: str, minutes: int, **kwargs: object) -> Run:
    return run(
        run_id,
        name,
        activation=NOW - timedelta(minutes=minutes),
        end=None,
        status=kwargs.pop("status", 1550),
        **kwargs,
    )


# --- Läuft zu lange -----------------------------------------------------------------------------


def test_overdue_uses_the_estimate_times_three_but_at_least_15_minutes() -> None:
    runs = [
        open_run(1, "JOBS.SCHAETZUNG", 31, estimated=600),  # Grenze 30 min
        open_run(2, "JOBS.KNAPP", 29, estimated=600),
        open_run(3, "JOBS.KURZ", 16, estimated=60),  # 3 min, aber mindestens 15
        open_run(4, "JOBS.KURZ2", 14, estimated=60),
    ]
    found = overdue_runs(runs, SETTINGS, NOW)
    assert [item.run.name for item in found] == ["JOBS.SCHAETZUNG", "JOBS.KURZ"]
    assert found[0].limit == timedelta(minutes=30)
    assert found[0].estimated


def test_overdue_without_estimate_uses_the_fixed_limit() -> None:
    runs = [open_run(1, "JOBS.OHNE", 4 * 60 + 1), open_run(2, "JOBS.FRUEH", 3 * 60)]
    found = overdue_runs(runs, SETTINGS, NOW)
    assert [item.run.name for item in found] == ["JOBS.OHNE"]
    assert found[0].limit == timedelta(hours=4)
    assert not found[0].estimated


def test_schedules_sleeping_and_unlisted_types_never_count_as_overdue() -> None:
    runs = [
        open_run(1, "JSCH.TAG", 600, type="JSCH"),
        open_run(2, "JOBP.SCHLAEFT", 600, type="JOBP", status=1701),
        open_run(3, "REPORT.X", 600, type="REPORT"),
    ]
    assert overdue_runs(runs, SETTINGS, NOW) == []


# --- Fehlgeschlagen -----------------------------------------------------------------------------


def test_a_failure_stays_until_a_later_run_of_the_same_object_succeeds() -> None:
    failed = run(1, "JOBS.EINS", status=1800, activation=NOW - timedelta(hours=2))
    cancelled = run(2, "JOBP.ZWEI", type="JOBP", status=1851)
    report = run(3, "REPORT.EINS", type="REPORT", status=1800)
    ended = [failed, cancelled, report]
    assert [r.name for r in failed_runs(ended, [], {}, SETTINGS)] == ["JOBP.ZWEI", "JOBS.EINS"]
    later_ok = {"JOBS.EINS": NOW - timedelta(hours=1)}
    assert [r.name for r in failed_runs(ended, [], later_ok, SETTINGS)] == ["JOBP.ZWEI"]
    earlier_ok = {"JOBS.EINS": NOW - timedelta(hours=3)}
    assert "JOBS.EINS" in [r.name for r in failed_runs(ended, [], earlier_ok, SETTINGS)]


def test_blocked_runs_are_failures_while_they_are_open() -> None:
    blocked = open_run(1, "JOBP.BLOCKIERT", 30, type="JOBP", status=1560)
    assert failed_runs([], [blocked], {}, SETTINGS) == [blocked]


# --- Gelernter Takt -----------------------------------------------------------------------------


def hourly(count: int, last: datetime) -> list[datetime]:
    return [last - timedelta(hours=i) for i in range(count)]


def test_an_hourly_job_learns_its_rhythm() -> None:
    learned = rhythm(hourly(10, NOW), SETTINGS)
    assert learned is not None
    assert learned.median == timedelta(hours=1)
    assert learned.threshold == timedelta(hours=2, minutes=15)


def test_too_few_runs_too_rare_or_irregular_jobs_have_no_rhythm() -> None:
    assert rhythm(hourly(4, NOW), SETTINGS) is None
    weekly_plus = [NOW - timedelta(days=8 * i) for i in range(6)]
    assert rhythm(weekly_plus, SETTINGS) is None
    irregular = [NOW - timedelta(minutes=m) for m in (0, 5, 10, 300, 305, 900, 2000, 2005)]
    assert rhythm(irregular, SETTINGS) is None
    assert rhythm(irregular, replace(SETTINGS, absent_max_spread=100_000)) is not None


def test_a_job_is_absent_after_twice_its_rhythm_plus_grace() -> None:
    activations = {
        ("JOBS.STUENDLICH", "JOBS"): hourly(10, NOW - timedelta(hours=2, minutes=16)),
        ("JOBS.PUENKTLICH", "JOBS"): hourly(10, NOW - timedelta(minutes=50)),
        ("JSCH.PLAN", "JSCH"): hourly(10, NOW - timedelta(hours=5)),
        ("REPORT.X", "REPORT"): hourly(10, NOW - timedelta(hours=5)),
    }
    absent, watched = absent_jobs(activations, [], SETTINGS, NOW)
    assert [job.name for job in absent] == ["JOBS.STUENDLICH"]
    assert absent[0].median == timedelta(hours=1)
    assert watched == 2


def test_a_running_job_is_not_absent() -> None:
    activations = {("JOBS.LANG", "JOBS"): hourly(10, NOW - timedelta(hours=5))}
    running = [open_run(9, "JOBS.LANG", 300)]
    assert absent_jobs(activations, running, SETTINGS, NOW)[0] == []


# --- Gesamt über die Datenbank ------------------------------------------------------------------


def test_evaluate_over_stored_runs(tmp_path: Path) -> None:
    database = Database(tmp_path / "portal.sqlite3")
    database.migrate()
    repository = AutomicRepository(database)
    raw = [
        parse_run(row(1, "JOBS.FEHLER", status=1800, activation=NOW - timedelta(minutes=30))),
        parse_run(
            row(2, "JOBS.HAENGT", status=1550, end=None, activation=NOW - timedelta(hours=5))
        ),
        parse_run(row(3, "REPORT.X", type="REPORT", activation=NOW - timedelta(minutes=10))),
    ]
    raw += [
        parse_run(row(100 + i, "JOBS.STUENDLICH", activation=t))
        for i, t in enumerate(hourly(8, NOW - timedelta(hours=3)))
    ]
    repository.store(raw, now=NOW)
    repository.record_fetch(NOW, ok=True, kind="initial", rows=len(raw))
    result = evaluate(repository, SETTINGS, NOW)
    assert [r.name for r in result.failed] == ["JOBS.FEHLER"]
    assert [item.run.name for item in result.overdue] == ["JOBS.HAENGT"]
    assert [job.name for job in result.absent] == ["JOBS.STUENDLICH"]
    assert result.last_activation == NOW - timedelta(minutes=10)
    assert result.silence == timedelta(minutes=10)
    assert result.counts[("JOBS", "failed")] == 1
    assert result.counts[("REPORT", "ok")] == 1
    assert result.last_hour[("JOBS", "failed")] == 1
    assert result.fetched
    assert result.failures_in_a_row == 0


@pytest.mark.parametrize("status", [1800, 1850, 1851, 1560, 1562])
def test_assumed_failure_codes_count_as_failed(status: int) -> None:
    from infraportal.automic.evaluate import state_of

    assert state_of(run(1, status=status)) == "failed"
