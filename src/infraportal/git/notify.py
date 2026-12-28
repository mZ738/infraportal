"""Git: Nachricht an die Beobachter eines Repositorys bei einem neuen Stand.

Wohin, entscheidet die Anwendung Monitoring (Standardziel der Person). Diese Anwendung kennt
sie nicht: ``web/apps.py`` gibt ``send`` mit. Ohne Monitoring gibt es nichts zu verschicken.

Typ und Zustellung teilt sie mit der Anwendung Dokumentation (``personalnotice.py`` im Kern).
"""

from __future__ import annotations

import logging
from collections.abc import Sequence

from .. import personalnotice
from ..personalnotice import Notice, NotifyError, Send

__all__ = [
    "KIND_CHANGED",
    "KIND_MERGE_REQUEST",
    "Notice",
    "NotifyError",
    "Send",
    "deliver",
]

logger = logging.getLogger(__name__)

KIND_CHANGED = "portal.git.changed"
KIND_MERGE_REQUEST = "portal.git.merge_request"
"""Merge Request angelegt, kommentiert, gemergt oder geschlossen (seit 3.56.0)."""


def deliver(send: Send | None, user_ids: Sequence[int], notice: Notice) -> None:
    """Ein Fehler beim Versand stört weder den Push noch die Seite."""
    personalnotice.deliver(send, user_ids, notice, logger=logger, label="Git")
