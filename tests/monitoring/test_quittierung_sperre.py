"""``ActiveAcks`` fragt den Alertmanager auch parallel nur einmal.

Seit 3.71.0 rendern die Seiten mit „Weitere Einträge, die hierauf verweisen“ im Threadpool. Ohne
Sperre fragten dann mehrere gleichzeitige Anfragen den Alertmanager je einmal (Zeitlimit 2 s) und
schrieben den Zwischenspeicher gleichzeitig.
"""

from __future__ import annotations

import threading

import pytest

from infraportal.monitoring.alertmanager import ActiveAcks, AlertmanagerClient, Silence


def test_parallel_pages_ask_the_alertmanager_once(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[int] = []
    inside = threading.Event()
    go_on = threading.Event()

    def silences(self: AlertmanagerClient) -> list[Silence]:
        asked.append(1)
        inside.set()
        go_on.wait(2)
        return []

    monkeypatch.setattr(AlertmanagerClient, "silences", silences)
    acks = ActiveAcks(AlertmanagerClient("http://127.0.0.1:9"))
    results: list[object] = []
    first = threading.Thread(target=lambda: results.append(acks()))
    first.start()
    assert inside.wait(5)
    second = threading.Thread(target=lambda: results.append(acks()))
    second.start()
    second.join(0.3)  # mit Sperre wartet der zweite auf den ersten
    go_on.set()
    first.join(5)
    second.join(5)
    assert results == [[], []]
    assert len(asked) == 1
