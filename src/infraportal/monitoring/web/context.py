"""Monitoring: was die Module der Oberfläche von create_app bekommen."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from fastapi import Request
from fastapi.responses import RedirectResponse, Response

from ...alertnotes import AlertNotes
from ...config import Settings
from ...db import Database
from ...repository import Session
from ...systems.repositories import SystemRepository
from ..alertmanager import Alert, AlertmanagerClient
from ..hints import HintService
from ..receivers import ReceiverStore
from ..service import MonitoringService


@dataclass(frozen=True)
class MonitoringContext:
    """Dienste und Helfer aus create_app; jedes Modul nimmt sich, was es braucht."""

    settings: Settings
    database: Database
    client: AlertmanagerClient
    receivers: ReceiverStore
    service: MonitoringService
    system_repository: SystemRepository
    notes: AlertNotes
    """Hinweise an die Ziele eines Alarms (quittiert, angenommen, abgegeben)."""
    hints: HintService
    """Versendet die Hinweise; für Aktionen über mehrere Alarme direkt (ein Hinweis je Ziel)."""
    render: Callable[..., Response]
    """(request, Vorlage, Sitzung, status_code=…, **Kontext) → Seite der Anwendung."""
    redirect: Callable[[str, str], RedirectResponse]
    """(Pfad in der Anwendung, auch mit ``?tab=``, Kürzel der Meldung) → Weiterleitung mit
    ``msg=``."""
    note: Callable[[Request, Session, str, str], None]
    """(request, Sitzung, Aktion, Ziel) → Zeile im Log und Eintrag im Änderungsprotokoll."""
    require_bundle: Callable[[], None]
    """404, solange das Bündel nicht eingeschaltet ist."""
    load_alerts: Callable[[], tuple[list[Alert], str]]
    """Alarme ohne Watchdog und Testalarm, nach Stufe und Beginn; dazu ein Fehlertext."""
    clean_comment: Callable[[str], str]
    """Grund in einer Zeile; ``ValueError``, wenn er zu lang ist."""
