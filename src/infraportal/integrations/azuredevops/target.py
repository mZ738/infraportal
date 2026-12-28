"""Ziel eines Tickets, das eine Anwendung selbst anlegt (Zertifikate, Firewall, AD-Vergleich).

Projekt, Zuweisung, übergeordnetes Element und Vorlage stellt jede dieser Anwendungen für sich
ein; die Schlüssel der Einstellungen bleiben ihre eigenen. Gemeinsam ist, was daraus wird: ein
``WorkItemDraft`` mit Titel und Beschreibung aus der Vorlage und einer Fälligkeit.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, tzinfo

from .client import WorkItemDraft


@dataclass(frozen=True)
class TicketTarget:
    """Ohne Projekt legt die Anwendung keine Tickets an."""

    project: str | None = None
    assigned_to: str | None = None
    parent_id: int | None = None
    template_text: str | None = None
    """Titel und Beschreibung, im Portal bearbeitet; ohne Eintrag die mitgelieferte Vorlage."""

    def draft(self, title: str, description_html: str, due_date: date | None) -> WorkItemDraft:
        return WorkItemDraft(
            project=self.project or "",
            title=title,
            description_html=description_html,
            due_date=due_date,
            assigned_to=self.assigned_to,
            parent_id=self.parent_id,
        )


def due_in(days: int, now: datetime, zone: tzinfo) -> date:
    """Fälligkeit so viele Tage nach heute, gerechnet in der Zeitzone des Portals: Kurz nach
    Mitternacht ist dort schon der neue Tag, in UTC noch der alte."""
    return now.astimezone(zone).date() + timedelta(days=days)
