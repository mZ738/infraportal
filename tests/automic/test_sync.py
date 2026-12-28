"""Seit 3.40.0: Abruf aus Automic - erster Abruf, Folgeabrufe, Aufbewahrung, Fehler."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest

from infraportal.automic.sync import AutomicSync
from infraportal.db import Database
from infraportal.jobs import JOB_AUTOMIC, last_runs

from .fake import NOW, SETTINGS, TOKEN, FakeAutomic, row


@pytest.fixture
def database(tmp_path: Path) -> Database:
    database = Database(tmp_path / "portal.sqlite3")
    database.migrate()
    return database


def test_the_first_fetch_loads_the_kept_days(database: Database) -> None:
    fake = FakeAutomic(
        runs=[
            row(1, activation=NOW - timedelta(days=29)),
            row(2, activation=NOW - timedelta(days=2)),
            row(3, activation=NOW - timedelta(days=40)),
        ]
    )
    sync = AutomicSync(database, SETTINGS, transport=fake)
    assert sync.run(NOW) == (True, "2 Läufe gelesen (erster Abruf)")
    assert sync.repository.count() == 2
    (query,) = fake.queries()
    assert query["time_frame_option"] == "activation"
    assert query["time_frame_from"] == "2026-11-03T12:00:00Z"
    fetch = sync.repository.fetches(1)[0]
    assert (fetch.ok, fetch.kind, fetch.rows) == (True, "initial", 2)
    assert last_runs(database)[JOB_AUTOMIC].ok


def test_later_fetches_read_ended_and_recent_runs_and_update_them(database: Database) -> None:
    fake = FakeAutomic(runs=[row(1, status=1550, end=None, status_text="Active")])
    sync = AutomicSync(database, SETTINGS, transport=fake)
    assert sync.run(NOW)[0]
    assert sync.repository.open_runs()[0].status == 1550
    fake.runs = [row(1, status=1800, status_text="ENDED_NOT_OK"), row(2)]
    fake.requests.clear()
    later = NOW + timedelta(minutes=5)
    ok, message = sync.run(later)
    assert ok, message
    ended, active = fake.queries()
    assert ended["time_frame_option"] == "end"
    # Mit 10 Minuten Überlappung ab dem Beginn des letzten gelungenen Abrufs.
    assert ended["time_frame_from"] == "2026-12-03T11:50:00Z"
    assert active["time_frame_option"] == "activation"
    assert active["time_frame_from"] == "2026-12-02T12:05:00Z"
    assert sync.repository.open_runs() == []
    assert sync.repository.count() == 2
    assert sync.repository.fetches(1)[0].kind == "update"


def test_old_runs_are_purged(database: Database) -> None:
    fake = FakeAutomic(runs=[row(1, activation=NOW - timedelta(days=5))])
    sync = AutomicSync(database, replace(SETTINGS, keep_days=7), transport=fake)
    assert sync.run(NOW)[0]
    assert sync.run(NOW + timedelta(days=3))[0]
    assert sync.repository.count() == 0


def test_a_failed_fetch_keeps_the_data_and_counts_in_a_row(database: Database) -> None:
    fake = FakeAutomic(runs=[row(1)])
    sync = AutomicSync(database, SETTINGS, transport=fake)
    assert sync.run(NOW)[0]
    fake.status = 500
    assert sync.run(NOW + timedelta(minutes=5)) == (False, "Automic antwortet mit HTTP 500")
    fake.status = 401
    ok, message = sync.run(NOW + timedelta(minutes=10))
    assert not ok
    assert TOKEN not in message
    assert sync.repository.failures_in_a_row() == (2, True)
    assert sync.repository.count() == 1
    assert not last_runs(database)[JOB_AUTOMIC].ok
    fake.status = 200
    assert sync.run(NOW + timedelta(minutes=15))[0]
    assert sync.repository.failures_in_a_row() == (0, False)


def test_due_follows_the_interval(database: Database) -> None:
    sync = AutomicSync(database, SETTINGS, transport=FakeAutomic())
    assert sync.due(NOW)
    assert sync.run(NOW)[0]
    assert not sync.due(NOW + timedelta(minutes=4))
    assert sync.due(NOW + timedelta(minutes=5))
    assert not AutomicSync(database, replace(SETTINGS, interval_minutes=0)).due(NOW)
    assert not AutomicSync(database, replace(SETTINGS, token="")).due(NOW)


def test_without_setup_nothing_is_fetched(database: Database) -> None:
    fake = FakeAutomic()
    sync = AutomicSync(database, replace(SETTINGS, url=""), transport=fake)
    assert sync.run(NOW) == (False, "Der Abruf ist nicht eingerichtet.")
    assert sync.check()[0] is False
    assert fake.requests == []
