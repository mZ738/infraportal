"""Ticket-Übersicht: Konstanten der Oberfläche."""

from __future__ import annotations

import logging
from pathlib import Path

from fastapi import Request
from starlette.exceptions import HTTPException as StarletteHTTPException

from ...config import TICKETBOARD_APP
from ...repository import Session
from ...ui.kit import can_write

logger = logging.getLogger("infraportal.ticketboard")
PREFIX = f"/{TICKETBOARD_APP}"
_PACKAGE_DIR = Path(__file__).parent.parent
_MAX_BODY_BYTES = 16 * 1024
_FIELDS = ("project", "show", "priority", "q", "person", "no_mail", "all", "tab")
_FLASH = {
    # „Jetzt abrufen“ läuft im Hintergrund.
    "started": (
        "success",
        "Der Abruf läuft im Hintergrund. Das Ergebnis steht nach dem Neuladen der Seite unter"
        " „Stand“.",
    ),
    "busy": ("info", "Ein Abruf läuft bereits."),
}


def may_ask_everyone(session: Session) -> bool:
    """„Alle Personen abfragen“ (seit 4.4.0): Admins und wer ein Sachgebiet leitet."""
    return session.user.is_admin or bool(session.user.lead_teams)


def may_see_people(request: Request, session: Session) -> bool:
    """Personen sieht die Rolle „Benutzer“, seit 4.4.0 auch eine Leitung mit „Nur-Lesen“."""
    return can_write(request) or may_ask_everyone(session)


def require_people(request: Request, session: Session, *, everyone: bool = False) -> None:
    allowed = may_ask_everyone(session) if everyone else may_see_people(request, session)
    if not allowed:
        raise StarletteHTTPException(status_code=403)
