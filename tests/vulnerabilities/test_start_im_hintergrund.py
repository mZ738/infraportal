"""Zwei Starts direkt hintereinander: genau einer meldet „gestartet“.

Bis 3.71.0 sah ``start_background()`` nur nach, ob die Sperre gehalten wird, und startete dann
einen Thread, der sie erst im Lauf nahm. Ein zweiter Start in diesem Augenblick meldete ebenfalls
„gestartet“; sein Lauf endete still mit „läuft schon“. Jetzt nimmt schon der Start die Sperre.
"""

from __future__ import annotations

from infraportal.db import Database
from infraportal.jobs import JOB_VULNERABILITIES, last_runs
from infraportal.vulnerabilities import sync as sync_module
from infraportal.vulnerabilities.client import SOURCE_FIXED, SOURCE_OPEN
from infraportal.vulnerabilities.sync import VulnerabilitySync

from ..conftest import HeldThreads
from .test_schwachstellen_kern import SETTINGS, database, row, transport  # noqa: F401


def test_two_starts_in_a_row_start_one_fetch(
    database: Database,  # noqa: F811
    held_threads: HeldThreads,
) -> None:
    pages = {SOURCE_OPEN: [row(plugin=1)], SOURCE_FIXED: []}
    sync = VulnerabilitySync(database, SETTINGS, transport=transport(pages))
    held_threads.hold(sync_module)
    assert [sync.start_background(), sync.start_background()] == [True, False]
    assert sync.running
    assert len(held_threads.pending) == 1
    # Der Zeitplan wartet nicht und meldet dasselbe wie bisher.
    assert sync.run() == (False, "Ein Abruf läuft schon.")
    held_threads.run()
    assert not sync.running
    assert last_runs(database)[JOB_VULNERABILITIES].ok
    assert len(sync.repository.runs(5)) == 1
    assert sync.start_background()
    held_threads.run()
    assert not sync.running
    assert len(sync.repository.runs(5)) == 2
