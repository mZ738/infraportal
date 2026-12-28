"""„Jetzt abrufen“ startet den Abruf im Hintergrund.

Bis 3.71.0 wartete die Anfrage auf den ganzen Abruf aus Azure DevOps; bei vielen Tickets dauerte
das Minuten, ein Proxy brach ab, und der Abruf lief ohne Rückmeldung weiter.
"""

from __future__ import annotations

import threading
import time

import pytest
from fastapi.testclient import TestClient

from ..conftest import background_done
from .test_ticket_uebersicht import FakeBoard, as_admin, board, client, settings  # noqa: F401


def test_start_returns_at_once_and_a_second_start_is_busy(
    client: TestClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    token = as_admin(client)
    release = threading.Event()
    real = FakeBoard.query_ids

    def held(self: FakeBoard, wiql: str, top: int | None = None) -> list[int]:
        release.wait(10)
        return real(self, wiql, top)

    monkeypatch.setattr(FakeBoard, "query_ids", held)
    try:
        started_at = time.monotonic()
        first = client.post(
            "/ticketboard/abrufen",
            data={"csrf_token": token, "project": "Projekt B"},
            follow_redirects=False,
        )
        assert time.monotonic() - started_at < 5
        assert first.headers["location"] == "/ticketboard/?project=Projekt+B&msg=started"
        running = client.get(first.headers["location"]).text
        assert "Der Abruf läuft im Hintergrund." in running
        assert "Gerade läuft ein Abruf." in running
        assert "disabled>Jetzt abrufen</button>" in running
        assert "Noch kein Abruf." in running
        second = client.post(
            "/ticketboard/abrufen", data={"csrf_token": token}, follow_redirects=False
        )
        assert second.headers["location"] == "/ticketboard/?msg=busy"
        assert "Ein Abruf läuft bereits." in client.get(second.headers["location"]).text
    finally:
        release.set()
    background_done(client, "ticketboard")
    page = client.get("/ticketboard/").text
    assert "Gerade läuft ein Abruf." not in page
    assert "Stand:" in page
    assert "Tickets in" in page
