"""Aufgaben: die Gruppen nach Fälligkeit auf „Meine Aufgaben“.

Dieselben Grenzen gelten für die eigenen Aufgaben (``web/lists.py``) und für die eigenen
Tickets aus Azure DevOps (``web/own_tickets.py``): überfällig, heute, diese Woche (bis
Sonntag), später, ohne Datum.

Was an einem Ticket am heutigen Tag hängt („überfällig seit n Tagen“, „liegengeblieben“),
rechnet ``own_rows`` einmal: für die Seite und für die Tagesübersicht (``notify.py``).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from ..tasklinks import OwnTicket, OwnTickets

DUE_GROUPS = (
    ("overdue", "Überfällig"),
    ("today", "Heute"),
    ("week", "Diese Woche"),
    ("later", "Später"),
    ("none", "Ohne Datum"),
)
"""Schlüssel und Überschrift, in der Reihenfolge der Anzeige."""


def due_key(due: date | None, today: date) -> str:
    """In welche Gruppe ein Fälligkeitsdatum gehört."""
    if due is None:
        return "none"
    if due < today:
        return "overdue"
    if due == today:
        return "today"
    if due <= today + timedelta(days=6 - today.weekday()):
        return "week"
    return "later"


@dataclass(frozen=True)
class OwnRow:
    """Ein Ticket mit dem, was am heutigen Tag daran hängt."""

    ticket: OwnTicket
    due_key: str
    """Gruppe nach Fälligkeit (``DUE_GROUPS``)."""
    days_overdue: int
    stale: bool
    days_inactive: int


def own_rows(own: OwnTickets | None, today: date) -> list[OwnRow]:
    """Die gelesenen Tickets in der Reihenfolge des Lesers, jedes mit Gruppe und Marken."""
    return [
        OwnRow(
            ticket=ticket,
            due_key=due_key(ticket.due, today),
            days_overdue=ticket.days_overdue(today),
            stale=ticket.stale(today),
            days_inactive=ticket.days_inactive(today),
        )
        for ticket in (own.tickets if own else ())
    ]
