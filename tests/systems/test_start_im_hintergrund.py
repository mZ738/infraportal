"""Zwei Starts direkt hintereinander: genau einer meldet „gestartet“.

Bis 3.71.0 sah ``start_background()`` nur nach, ob die Sperre gehalten wird, und startete dann
einen Thread, der sie erst im Lauf nahm. Ein zweiter Start in diesem Augenblick meldete ebenfalls
„gestartet“; sein Lauf endete still mit „läuft schon“. Jetzt nimmt schon der Start die Sperre.
"""

from __future__ import annotations

from infraportal.db import Database
from infraportal.integrations import remote
from infraportal.jobs import JOB_INVENTORY, last_runs
from infraportal.systems import inventory as inv

from ..conftest import HeldThreads
from .test_inventarisierung import add_system, database, payload, service  # noqa: F401


def test_two_starts_in_a_row_start_one_run(
    database: Database,  # noqa: F811
    held_threads: HeldThreads,
) -> None:
    add_system(database)
    worker = service(database, lambda host, settings: remote.Outcome(payload=payload()))
    held_threads.hold(inv)
    assert [worker.start_background(force=True), worker.start_background(force=True)] == [
        True,
        False,
    ]
    assert worker.running
    assert len(held_threads.pending) == 1
    # Der Zeitplan wartet nicht und meldet dasselbe wie bisher.
    assert worker.run_once(force=True) == (0, 0)
    assert JOB_INVENTORY not in last_runs(database)
    held_threads.run()
    assert not worker.running
    assert last_runs(database)[JOB_INVENTORY].summary == "1 abgefragt, 0 fehlgeschlagen"
    assert worker.start_background(force=True)
    held_threads.run()
    assert not worker.running
