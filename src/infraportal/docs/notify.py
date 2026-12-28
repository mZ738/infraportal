"""Dokumentation: Nachrichten an einzelne Personen (Beobachten, gemeldete Fehler, Anträge).

Wohin, entscheidet die Anwendung Monitoring (persönliche Ziele, Standardziel). Diese Anwendung
kennt sie nicht: ``web/apps.py`` gibt ``send`` mit. Ohne Monitoring gibt es kein ``send`` und
damit nichts zu verschicken; die Seiten der Anwendung zeigen dasselbe.

Typ und Zustellung teilt sie mit der Anwendung Git (``personalnotice.py`` im Kern).
"""

from __future__ import annotations

import logging
from collections.abc import Sequence

from .. import personalnotice
from ..personalnotice import Notice, NotifyError, Send

__all__ = [
    "KIND_CHANGED",
    "KIND_CHANGE_REQUEST",
    "KIND_REPORT",
    "Notice",
    "NotifyError",
    "Send",
    "deliver",
]

logger = logging.getLogger(__name__)

KIND_CHANGED = "portal.docs.changed"
KIND_REPORT = "portal.docs.report"
KIND_CHANGE_REQUEST = "portal.docs.change"


def deliver(send: Send | None, user_ids: Sequence[int], notice: Notice) -> None:
    """Für eine Hintergrundaufgabe nach der Antwort: Ein Fehler stört niemanden."""
    personalnotice.deliver(send, user_ids, notice, logger=logger, label="Dokumentation")
