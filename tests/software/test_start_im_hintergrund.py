"""Zwei Starts direkt hintereinander: genau einer meldet „gestartet“.

Bis 3.71.0 sah ``start_background()`` nur nach, ob die Sperre gehalten wird, und startete dann
einen Thread, der sie erst im Lauf nahm. Ein zweiter Start in diesem Augenblick meldete ebenfalls
„gestartet“; sein Lauf endete still mit „läuft schon“. Jetzt nimmt schon der Start die Sperre.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from infraportal.config import load_settings
from infraportal.db import Database
from infraportal.software import scanner as scanner_module
from infraportal.software.scanner import Scanner

from ..conftest import HeldThreads, base_env


@pytest.fixture
def scanner(tmp_path: Path) -> Scanner:
    settings = load_settings(base_env(tmp_path))
    database = Database(settings.database_path)
    database.migrate()
    return Scanner(database, settings.software)


def test_two_starts_in_a_row_start_one_scan(scanner: Scanner, held_threads: HeldThreads) -> None:
    held_threads.hold(scanner_module)
    assert [scanner.start_background(), scanner.start_background()] == [True, False]
    assert scanner.running
    assert len(held_threads.pending) == 1
    # Der Zeitplan wartet nicht und meldet dasselbe wie bisher.
    assert scanner.run() is False
    assert scanner.last_run is None
    held_threads.run()
    assert not scanner.running
    assert scanner.last_run is not None
    assert scanner.start_background()
    held_threads.run()
    assert not scanner.running


def test_a_failing_background_scan_releases_the_lock(
    scanner: Scanner, held_threads: HeldThreads, monkeypatch: pytest.MonkeyPatch
) -> None:
    held_threads.hold(scanner_module)

    def broken() -> None:
        raise RuntimeError("Datenbank nicht lesbar")

    monkeypatch.setattr(scanner, "_sources", broken)
    assert scanner.start_background()
    held_threads.run()
    assert not scanner.running
