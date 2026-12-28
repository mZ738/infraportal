"""AD-Gruppen-Wächter: was die Module der Oberfläche von create_app bekommen."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from fastapi import Request
from fastapi.templating import Jinja2Templates

from ...alertnotes import AlertNotes
from ...config import Settings
from ...db import Database
from ...repository import Session
from ..config import WatchSettings
from ..repository import WatchRepository
from ..sync import WatchSync


@dataclass(frozen=True)
class AdwatchContext:
    """Dienste und Helfer aus create_app; jedes Modul nimmt sich, was es braucht."""

    settings: Settings
    database: Database
    config: WatchSettings
    repository: WatchRepository
    sync: WatchSync | None
    """None, solange kein Verzeichnis angebunden ist."""
    templates: Jinja2Templates
    log: Callable[[Request, Session, str, str], None]
    """Eintrag im Änderungsprotokoll: (request, Sitzung, Aktion, Ziel)."""
    alert_notes: AlertNotes | None
