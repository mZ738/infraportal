"""Checklisten für die Bereitstellung von SAP Support Packages: Punkte und ihre Werte."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

MAX_LISTS = 50
"""So viele Checklisten nimmt die Seite „Listen“ höchstens an (seit 4.6.0)."""
MAX_LIST_NAME = 100

STATUS_OPEN = "offen"
STATUS_WORKING = "in_arbeit"
STATUS_DONE = "erledigt"
STATUS_TITLES = {
    STATUS_OPEN: "Offen",
    STATUS_WORKING: "In Arbeit",
    STATUS_DONE: "Erledigt",
}

NO_SYSTEM = "-"
"""Auswahl „ohne System“: Punkte, denen noch keines zugeordnet ist: die Beispiele einer neuen
Installation und Punkte aus der Zeit vor 4.4.0."""

MAX_TITLE = 200
MAX_DESCRIPTION = 4000
MAX_TENANTS = 2000


@dataclass(frozen=True)
class ItemData:
    """Was das Formular eines Punkts setzt."""

    checklist: str
    title: str
    description: str = ""
    tenants: str = ""
    assignee_id: int | None = None
    due_on: date | None = None
    status: str = STATUS_OPEN
    ticket_id: int | None = None
    task_id: int | None = None
    system: str = ""
    """SAP-System (seit 4.4.0); leer nur bei den Beispielen und bei Punkten von vorher."""


@dataclass(frozen=True)
class Item(ItemData):
    """Ein Punkt der Checkliste, wie er gespeichert ist."""

    id: int = 0
    assignee_name: str = ""

    @property
    def status_title(self) -> str:
        return STATUS_TITLES.get(self.status, self.status)

    @property
    def system_key(self) -> str:
        """Wert der Systemauswahl, unter dem dieser Punkt steht."""
        return self.system or NO_SYSTEM

    def overdue(self, today: date) -> bool:
        return self.due_on is not None and self.due_on < today and self.status != STATUS_DONE


@dataclass(frozen=True)
class Person:
    """Ein Benutzer, der für einen Punkt verantwortlich sein kann."""

    id: int
    label: str


def split_tenants(raw: str) -> list[str]:
    """„A, B“ als Liste: getrimmt, ohne Doppelte (Groß- und Kleinschreibung egal)."""
    seen: dict[str, str] = {}
    for part in raw.split(","):
        value = " ".join(part.split())
        if value:
            seen.setdefault(value.casefold(), value)
    return list(seen.values())
