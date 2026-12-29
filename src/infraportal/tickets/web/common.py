"""Tickets: Konstanten und Hilfsfunktionen der Oberfläche."""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path

from ...config import TICKETS_APP
from ...repository import Session
from ..images import MAX_IMAGES_BYTES
from ..importfile import MAX_FILE_BYTES

logger = logging.getLogger("infraportal.tickets")
PREFIX = f"/{TICKETS_APP}"
_PACKAGE_DIR = Path(__file__).parent.parent
_MAX_BODY_BYTES = max(MAX_FILE_BYTES, MAX_IMAGES_BYTES) + 256 * 1024
"""Seit 4.2.0 mit Platz für die JSON-Datei der Spezialfunktionen, seit 4.6.0 für die Bilder
eines Tickets samt dem Rest des Formulars; zusammen bleibt das unter der Grenze von IIS
(21 MiB)."""
FETCH_HEADER = "x-portal-fetch"
"""Setzt ticket.js: Die Antwort kommt dann als JSON, damit die Seite den neuen Tab lenken kann."""
_FLASH = {
    "reloaded": ("success", "Die Hierarchie ist neu aus Azure DevOps gelesen."),
    "epics_saved": ("success", "Die {TERM.many} der Epics sind gespeichert."),
    "template_saved": ("success", "Die Formularvorlage ist gespeichert."),
    "template_deleted": ("success", "Die Formularvorlage ist gelöscht."),
    "import_discarded": ("success", "Die Vorschau ist verworfen; angelegt wurde nichts."),
}
# Felder, die das Portal an jeder Aufgabe setzt oder die Azure DevOps selbst füllt. Die beiden
# Nummern leitet Azure DevOps aus Bereichs- und Iterationspfad ab.
_SET_BY_PORTAL = (
    "System.Title",
    "System.AreaPath",
    "System.IterationPath",
    "System.AreaId",
    "System.IterationId",
)
Tenants = Callable[[], list[str]]
Teams = Callable[[], list[str]]
"""Vorschlagsliste „Sachgebiet“ (seit 4.4.0)."""
TaskTitle = Callable[[int, Session], str | None]
"""Titel einer Aufgabe der Anwendung Aufgaben, zur Anzeige für diesen Benutzer; None, wenn es
sie für ihn nicht gibt (auch wegen der Einschränkung nach Sachgebiet)."""
TaskTicketed = Callable[[int, int, Session, str, bool, str], bool]
"""(Aufgabe, Ticket-Nummer, Sitzung, Titel des Tickets, als Punkt der Checkliste, Auswahl „danach“):
vermerkt das Ticket an der Aufgabe; False, wenn es sie nicht mehr gibt. Die letzten drei seit
3.59.0: Der Punkt hakt sich ab, sobald das Ticket erledigt oder geschlossen ist."""


def owner_of(session: Session) -> str | None:
    """Wessen Einträge der Seite „Angelegt“ diese Person sieht (seit 4.7.0): die selbst
    angelegten; None heißt alle (Admin)."""
    return None if session.user.is_admin else session.user.username


def _int(value: str | None) -> int | None:
    return (
        int(value) if value and value.isascii() and value.isdigit() and len(value) <= 10 else None
    )
