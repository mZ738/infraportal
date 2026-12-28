"""Die Ticket-Übersicht bewertet die Tickets einmal je Anfrage.

Bis 3.71.0 las „Personen anzeigen“ den gespeicherten Stand zweimal und bewertete jedes Ticket
zweimal: einmal für den Filter, ein zweites Mal beim Rendern der Seite.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from infraportal.ticketboard.repository import BoardRepository

from .test_ticket_uebersicht import board, client, fetched, settings  # noqa: F401


@pytest.fixture
def reads(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Je Lesen des gespeicherten Stands ein Eintrag."""
    seen: list[int] = []
    real = BoardRepository.tickets

    def tickets(self: BoardRepository) -> object:
        found = real(self)
        seen.append(len(found))
        return found

    monkeypatch.setattr(BoardRepository, "tickets", tickets)
    return seen


def test_each_request_rates_the_tickets_once(client: TestClient, reads: list[int]) -> None:  # noqa: F811
    token = fetched(client)
    for answer in (
        lambda: client.get("/ticketboard/"),
        lambda: client.get("/ticketboard/", params={"tab": "projekte"}),
        lambda: client.post("/ticketboard/personen", data={"csrf_token": token}),
        lambda: client.get("/ticketboard/export.csv"),
        lambda: client.post("/ticketboard/export.csv", data={"csrf_token": token}),
    ):
        reads.clear()
        response = answer()
        assert response.status_code == 200
        assert len(reads) == 1, response.request.url
