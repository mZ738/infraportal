"""Zwei Starts direkt hintereinander: genau einer meldet „gestartet“.

Bis 3.71.0 sah ``start_background()`` nur nach, ob die Sperre gehalten wird, und startete dann
einen Thread, der sie erst im Lauf nahm. Ein zweiter Start in diesem Augenblick meldete ebenfalls
„gestartet“; sein Lauf endete still mit „läuft schon“. Jetzt nimmt schon der Start die Sperre.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from infraportal.automic import sync as sync_module
from infraportal.automic.sync import AutomicSync
from infraportal.db import Database
from infraportal.jobs import JOB_AUTOMIC, last_runs

from ..conftest import HeldThreads
from .fake import SETTINGS, FakeAutomic, row


@pytest.fixture
def database(tmp_path: Path) -> Database:
    database = Database(tmp_path / "portal.sqlite3")
    database.migrate()
    return database


def test_two_starts_in_a_row_start_one_fetch(database: Database, held_threads: HeldThreads) -> None:
    sync = AutomicSync(database, SETTINGS, transport=FakeAutomic(runs=[row(1)]))
    held_threads.hold(sync_module)
    assert [sync.start_background(), sync.start_background()] == [True, False]
    assert sync.running
    assert len(held_threads.pending) == 1
    # Der Zeitplan wartet nicht und meldet dasselbe wie bisher.
    assert sync.run() == (False, "Ein Abruf läuft schon.")
    held_threads.run()
    assert not sync.running
    assert last_runs(database)[JOB_AUTOMIC].ok
    assert len(sync.repository.fetches(5)) == 1
    assert sync.start_background()
    held_threads.run()
    assert not sync.running
    assert len(sync.repository.fetches(5)) == 2


def test_a_failing_background_fetch_releases_the_lock(
    database: Database, held_threads: HeldThreads, monkeypatch: pytest.MonkeyPatch
) -> None:
    sync = AutomicSync(database, SETTINGS, transport=FakeAutomic(runs=[row(1)]))
    held_threads.hold(sync_module)

    def broken() -> None:
        raise RuntimeError("Datenbank nicht lesbar")

    monkeypatch.setattr(sync.repository, "last_success", broken)
    assert sync.start_background()
    held_threads.run()
    assert not sync.running
