"""Automic: was die Module der Oberfläche von create_app bekommen."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import tzinfo

from fastapi import Request
from fastapi.responses import Response

from ...alertnotes import AlertNotes
from ...config import AppConfig
from ...repository import Session
from ..agents import ServerSource
from ..config import AutomicSettings
from ..history import HistoryStore
from ..reported import ReportedChecks
from ..repository import AutomicRepository
from ..sync import AutomicSync


@dataclass(frozen=True)
class AutomicContext:
    """Dienste und Helfer aus create_app; jedes Modul nimmt sich, was es braucht."""

    app: AppConfig
    """Kennung und eingestellter Titel der Anwendung."""
    config: AutomicSettings
    repository: AutomicRepository
    sync: AutomicSync
    history: HistoryStore
    """Tageswerte je Objekt für Verlauf und Ranglisten."""
    zone: tzinfo
    """Zeitzone der Anzeige, für die Marken der Kurven."""
    render: Callable[..., Response]
    """(Anfrage, Vorlage, Sitzung, status_code=…, **Werte) → Seite."""
    note: Callable[[Request, Session, str, str, str], None]
    """(Anfrage, Sitzung, Aktion, Ziel, Ergebnis) → Eintrag im Änderungsprotokoll."""
    labelled: Callable[[str], str]
    """Objektname → „Beschreibung (OBJEKT)“, ohne Beschreibung nur der Name."""
    alert_notes: AlertNotes | None = None
    servers: ServerSource | None = None
    """Seit 4.13.0: die Server für die Zuordnung der Agenten; None = keine Zuordnung."""
    reported: ReportedChecks | None = None
    """Gemeldete Prüfungen des Monitorings, beim Löschen eines Jobs; None = keine."""
