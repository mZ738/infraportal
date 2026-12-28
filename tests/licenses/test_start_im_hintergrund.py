"""Zwei Starts direkt hintereinander: genau einer meldet „gestartet“.

Bis 3.71.0 sah ``start_background()`` nur nach, ob die Sperre gehalten wird, und startete dann
einen Thread, der sie erst im Lauf nahm. Ein zweiter Start in diesem Augenblick meldete ebenfalls
„gestartet“; sein Lauf endete still mit „läuft schon“. Jetzt nimmt schon der Start die Sperre.
"""

from __future__ import annotations

from infraportal.db import Database
from infraportal.jobs import JOB_LICENSES, last_runs
from infraportal.licenses import sync as sync_module

from ..conftest import HeldThreads
from .fake import FakeAzdo
from .test_sync import ONPREM, database, sync_for  # noqa: F401


def test_two_starts_in_a_row_start_one_fetch(
    database: Database,  # noqa: F811
    held_threads: HeldThreads,
) -> None:
    sync = sync_for(database, azure_devops=ONPREM, transport=FakeAzdo())
    held_threads.hold(sync_module)
    assert [sync.start_background(), sync.start_background()] == [True, False]
    assert sync.running
    assert len(held_threads.pending) == 1
    # Der Zeitplan wartet nicht und meldet dasselbe wie bisher.
    assert sync.run() == (False, "Ein Abruf läuft schon.")
    assert JOB_LICENSES not in last_runs(database)
    held_threads.run()
    assert not sync.running
    assert JOB_LICENSES in last_runs(database)
    assert sync.start_background()
    held_threads.run()
    assert not sync.running


def test_the_lockout_check_does_not_block_a_start(
    database: Database,  # noqa: F811
    held_threads: HeldThreads,
) -> None:
    """Zwei Sperren: Die Prüfung auf gesperrte Konten hat ihre eigene; sie läuft nur im Zeitplan."""
    sync = sync_for(database, azure_devops=ONPREM, transport=FakeAzdo())
    held_threads.hold(sync_module)
    assert sync._lockout_lock.acquire(blocking=False)
    try:
        assert not sync.running
        assert sync.start_background()
    finally:
        sync._lockout_lock.release()
    held_threads.run()
    assert not sync.running
