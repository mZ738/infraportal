"""Die Zeitpläne fragen „fällig?“ nicht im Event-Loop.

``due()`` und ``lock_due()`` lesen den letzten Lauf aus SQLite. Bis 3.71.0 fragten fünf Zeitpläne
das alle 30 bis 60 Sekunden direkt im Event-Loop; bei belegter Datenbank stand dann jede Anfrage
bis zu zehn Sekunden (``busy_timeout``).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from typing import Any

import pytest

from infraportal.adwatch.sync import run_watch_scheduler
from infraportal.automic.sync import run_automic_scheduler
from infraportal.licenses.sync import run_license_scheduler
from infraportal.ticketboard.sync import run_board_scheduler
from infraportal.vulnerabilities.sync import run_vulnerability_scheduler


class StopError(Exception):
    """Beendet die Schleife nach dem ersten Takt."""


def _where() -> str:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return "thread"
    return "loop"


class FakeSync:
    """Zeichnet auf, wo der Zeitplan fragt; nichts ist fällig."""

    def __init__(self) -> None:
        self.seen: list[tuple[str, str]] = []

    def _note(self, name: str) -> None:
        self.seen.append((name, _where()))

    def due(self) -> bool:
        self._note("due")
        return False

    def lock_due(self) -> bool:
        self._note("lock_due")
        return False

    def run(self) -> None:
        self._note("run")

    def check_locks(self) -> None:
        self._note("check_locks")

    def prune_history(self) -> None:
        self._note("prune_history")


SCHEDULERS: dict[str, Callable[[Any], Coroutine[Any, Any, None]]] = {
    "adwatch": run_watch_scheduler,
    "automic": run_automic_scheduler,
    "licenses": run_license_scheduler,
    "ticketboard": run_board_scheduler,
    "vulnerabilities": run_vulnerability_scheduler,
}


@pytest.mark.parametrize("name", sorted(SCHEDULERS))
def test_the_scheduler_asks_off_the_loop(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    sleeps = 0

    async def fake_sleep(seconds: float) -> None:
        nonlocal sleeps
        sleeps += 1
        if sleeps > 1:  # die Wartezeit nach dem Start, dann ein Takt
            raise StopError

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    sync = FakeSync()
    with pytest.raises(StopError):
        asyncio.run(SCHEDULERS[name](sync))
    asked = {call for call, _ in sync.seen}
    assert "due" in asked
    if name == "licenses":
        assert {"lock_due", "prune_history"} <= asked
    assert [call for call, where in sync.seen if where != "thread"] == []
