"""Berichte: was die Module der Oberfläche von create_app bekommen."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from fastapi import Request
from fastapi.responses import Response

from ...config import Settings
from ...db import Database
from ...ticketboard.states import StateRepository
from ..period import Period


@dataclass(frozen=True)
class ReportsContext:
    """Dienste und Helfer aus create_app; jedes Modul nimmt sich, was es braucht."""

    settings: Settings
    database: Database
    states: StateRepository
    page: Callable[..., Response]
    """(request, Sitzung, Vorlage, Pfad, Zeitraum, **Kontext) → Seite eines Berichts."""
    require: Callable[[Request, str], None]
    """403, wenn der Benutzer die Anwendung nicht öffnen darf."""
    chosen: Callable[[Request], Period]
    """Der Zeitraum aus der Adresse."""
    chosen_team: Callable[[Request], str]
    """Der Teamfilter aus der Adresse; leer, wenn es das Team nicht gibt oder der Benutzer es
    nicht sehen darf."""
    allowed_apps: Callable[[Request], dict[str, tuple[str, str]]]
    """Anwendungen, die der Benutzer öffnen darf: Kennung → (Titel, Adresse)."""
