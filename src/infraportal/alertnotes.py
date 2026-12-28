"""Hinweise zu einem Alarm: geklärt, quittiert, angenommen, abgegeben (seit 3.63.0).

Wer einen Befund klärt, einen Alarm quittiert oder sich seiner annimmt, soll das den Zielen des
Alarms mitteilen können. Die Anwendungen, in denen das geschieht (Server / Systeme, Automic,
AD-Gruppen-Wächter), dürfen das Monitoring nicht alle importieren (``pyproject.toml``, Vertrag
„anwendungen“). Dieses Modul gehört zu keiner Anwendung: Sie melden hier, das Monitoring hängt
sich als Abnehmer ein. Ohne Monitoring geschieht nichts.

Seit 5.0.0 auch der Weg zurück: Die Alarmliste klärt mehrere Befunde auf einmal. Jede Anwendung
bietet dafür an, wie sie den Befund zu einer Alarmart klärt (:meth:`AlertNotes.offer`). Die Rolle
in dieser Anwendung prüft :meth:`AlertNotes.clear` vor jedem Aufruf, die Einschränkung auf
Sachgebiete gilt über die Datenbank wie auf ihren eigenen Seiten.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime

from starlette.requests import Request

from .config import AppConfig
from .repository import Session

logger = logging.getLogger(__name__)

CLEARED = "cleared"
ACKED = "acked"
CLAIMED = "claimed"
RELEASED = "released"


@dataclass(frozen=True)
class AlertNote:
    kind: str
    by: str
    """Benutzername im Portal."""
    fingerprint: str = ""
    """Der Alarm selbst, wenn er bekannt ist (Alarmliste)."""
    alertname: str = ""
    match: Mapping[str, str] = field(default_factory=dict)
    """Sonst: Name der Regel und die Labels, an denen der Alarm zu erkennen ist."""
    reason: str = ""
    until: datetime | None = None
    """Ende einer Quittierung; ``None`` mit ``forever`` heißt unbegrenzt."""
    forever: bool = False
    previous: str = ""
    """Wer den Alarm vorher angenommen hatte (Übernahme)."""


Sink = Callable[[AlertNote], None]


class NotClearableError(Exception):
    """Der Befund lässt sich nicht klären; der Text sagt dem Benutzer, warum."""


Clearer = Callable[[Request, Session, Mapping[str, str], str], AlertNote]
"""(Anfrage, Sitzung, Labels des Alarms, Grund) → klärt den Befund, schreibt ihn ins
Änderungsprotokoll und liefert den Hinweis dazu, ohne ihn zu verschicken. Sonst
``NotClearableError``."""


def _writes(session: Session, app: AppConfig) -> bool:
    """Zugang und Rolle „Benutzer“ in der Anwendung, wie sie ihre eigenen Seiten verlangen."""
    return session.user.can_use(app.id) and session.user.within(app.id).can_write


class AlertNotes:
    """Verteiler mit höchstens einem Abnehmer; ein Fehler dort stört die Anfrage nie."""

    def __init__(self) -> None:
        self._sink: Sink | None = None
        self._clearers: dict[str, tuple[AppConfig, Clearer]] = {}

    def offer(self, alertname: str, app: AppConfig, clearer: Clearer) -> None:
        """Eine Anwendung klärt die Befunde hinter dieser Alarmart."""
        self._clearers[alertname] = (app, clearer)

    def can_clear(self, session: Session, alertname: str) -> bool:
        """Gibt es für diese Alarmart ein „geklärt“, und darf der Benutzer es dort?"""
        found = self._clearers.get(alertname)
        return found is not None and _writes(session, found[0])

    def clear(
        self,
        request: Request,
        session: Session,
        alertname: str,
        labels: Mapping[str, str],
        reason: str,
    ) -> AlertNote:
        found = self._clearers.get(alertname)
        if found is None:
            raise NotClearableError("Diese Alarmart lässt sich nicht als geklärt markieren")
        app, clearer = found
        if not _writes(session, app):
            raise NotClearableError(f"Dafür fehlt die Rolle „Benutzer“ in „{app.title}“")
        return clearer(request, session, labels, reason)

    def connect(self, sink: Sink) -> None:
        self._sink = sink

    def announce(self, note: AlertNote) -> None:
        if self._sink is None:
            return
        try:
            self._sink(note)
        except Exception as exc:  # Der Hinweis ist Beiwerk: Die Änderung selbst ist geschehen.
            logger.error("Hinweis zu einem Alarm: %s", type(exc).__name__)
