"""Tickets als Punkte der Checkliste abgleichen (seit 3.59.0).

Ein Punkt, der an ein Ticket gebunden ist, hakt sich ab, sobald das Ticket in Azure DevOps
erledigt oder geschlossen ist. Beim Öffnen einer Aufgabe gleicht die Seite ihre Punkte selbst ab;
dieser Lauf sorgt dafür, dass es auch geschieht, wenn niemand die Aufgabe öffnet: alle fünf
Minuten, für alle nicht erledigten Aufgaben, in Paketen von 200 Tickets.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime

from ..db import Database
from ..jobs import JOB_TICKET_ITEMS, run_periodic
from ..tasklinks import TicketFactsReader
from .repository import TaskRepository

logger = logging.getLogger("infraportal.tasks")
CHECK_SECONDS = 300
BATCH = 200
"""So viele Nummern nimmt der Leser der Ticket-Angaben je Aufruf höchstens."""


@dataclass
class TicketSync:
    repository: TaskRepository
    facts: TicketFactsReader
    now: Callable[[], datetime]
    today: Callable[[], date]

    def run(self) -> list[int]:
        """Ein Durchgang; liefert die Nummern der geänderten Aufgaben. Ist Azure DevOps nicht
        lesbar, bleibt alles, wie es ist."""
        # Seit 3.70.0 auch die Tickets, auf die eine Blockade wartet.
        numbers = sorted(
            {item.number for item in self.repository.ticket_items()}
            | set(self.repository.blocked_tickets())
        )
        closed: dict[int, bool] = {}
        for start in range(0, len(numbers), BATCH):
            found = self.facts(numbers[start : start + BATCH])
            if found is None:
                return []
            closed.update({number: facts.closed for number, facts in found.items()})
        if not closed:
            return []
        changed = self.repository.sync_ticket_items(closed, now=self.now(), today=self.today())
        if changed:
            logger.info("Checkliste nach Tickets abgeglichen: %s Aufgaben geändert", len(changed))
        freed = self.repository.release_tickets(closed, now=self.now())
        if freed:
            logger.info("Blockaden nach Tickets aufgehoben: %s Aufgaben", len(freed))
        return sorted({*changed, *freed})


async def run_ticket_sync(sync: TicketSync, database: Database | None = None) -> None:
    """Gleicht alle fünf Minuten ab, zum ersten Mal fünf Minuten nach dem Start; ein Fehler
    beendet den Takt nicht. Mit ``database`` steht der Lauf auf der Seite Info."""
    await run_periodic(
        JOB_TICKET_ITEMS,
        sync.run,
        interval=CHECK_SECONDS,
        first_delay=CHECK_SECONDS,
        log=logger,
        database=database,
        summary=lambda changed: f"{len(changed)} Aufgaben geändert",
    )
