"""Aufgaben nach dem Löschen eines Eintrags, auf den noch verwiesen wird (seit 3.65.0).

Wird ein Eintrag gelöscht, führen ``#``-Verweise darauf in Dokumenten
und in Notizen anderer Anwendungen ins Leere, ohne dass es jemand merkt. Deshalb:

* **Vorher** zeigt die Bestätigungsseite, welche Dokumente und Notizen auf den Eintrag verweisen
  und wie viele offene Aufgaben ihn nennen (``Followups.preview``).
* **Danach** bekommt je zuständige Person eine Aufgabe „<Art> <Name> gelöscht: Verweise prüfen“
  mit einem Punkt der Checkliste je Dokument oder Notiz. Zuständig ist die Person des Dokuments;
  ohne sie und für Notizen die Person, die gelöscht hat. Offene Aufgaben, die auf den Eintrag
  verweisen, bekommen einen Kommentar (``Followups.after_delete``).
* Ein Dokument, dessen Datei sieben Tage fehlt, gilt als gelöscht; das prüft der stündliche Lauf
  der Dokumentation (``Followups.after_missing``).

Die Anwendungen kennen hier nur die Schnittstelle. Die Umsetzung mit den Anwendungen Aufgaben und
Dokumentation liegt in ``web/followups.py``, weil die Anwendungen einander nicht importieren.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from fastapi import Request
from starlette.background import BackgroundTask

from .tasklinks import label_of

logger = logging.getLogger(__name__)

MISSING_DAYS = 7
"""So lange muss die Datei eines Dokuments fehlen, bis Aufgaben entstehen: Eine kurz
verschobene oder umbenannte Datei löst nichts aus."""


@dataclass(frozen=True)
class Gone:
    """Ein gelöschter Eintrag; Name und Sachgebiet werden vor dem Löschen gelesen."""

    prefix: str
    id: int
    name: str
    team: str = ""

    @property
    def label(self) -> str:
        return label_of(self.prefix) or "Eintrag"

    @property
    def token(self) -> str:
        return f"#{self.prefix}/{self.id}"

    @property
    def title(self) -> str:
        return f"{self.label} {self.name}".strip()


@dataclass(frozen=True)
class Referrer:
    """Ein Dokument oder eine Notiz, die auf einen der gelöschten Einträge verweist."""

    label: str
    name: str
    url: str


@dataclass(frozen=True)
class Preview:
    shown: tuple[Referrer, ...]
    """Was die Person, die löscht, öffnen darf."""
    hidden: int
    """Weitere Dokumente und Notizen, die sie nicht öffnen darf."""
    tasks: int
    """Offene Aufgaben, die auf den Eintrag verweisen und einen Kommentar bekommen."""
    with_tasks: bool
    """Ob danach Aufgaben entstehen (nur mit der Anwendung Aufgaben)."""

    @property
    def referrers(self) -> int:
        return len(self.shown) + self.hidden


class Followups(Protocol):
    def preview(self, request: Request, gone: Sequence[Gone]) -> Preview | None:
        """Was auf die Einträge verweist; None, wenn nichts."""
        ...

    def after_delete(self, request: Request, gone: Sequence[Gone]) -> BackgroundTask | None:
        """Nach dem Löschen: Aufgaben und Kommentare anlegen. Die Nachrichten an die
        zuständigen Personen gehen als Hintergrundaufgabe nach der Antwort."""
        ...

    def after_missing(self, gone: Gone, owner_id: int | None) -> int:
        """Für ein Dokument, dessen Datei seit ``MISSING_DAYS`` Tagen fehlt; ohne Anfrage, die
        zuständige Person des Dokuments springt für die Person ein, die gelöscht hätte. Liefert
        die Zahl der angelegten Aufgaben."""
        ...


def preview(followups: Followups | None, request: Request, gone: Sequence[Gone]) -> Preview | None:
    """Für die Bestätigungsseite; ein Fehler bei der Suche nimmt nur den Hinweis weg."""
    if followups is None:
        return None
    try:
        return followups.preview(request, gone)
    except Exception as exc:
        logger.error("Folgeaufgaben: Suche (%s)", type(exc).__name__)
        return None


def after_delete(
    followups: Followups | None, request: Request, gone: Sequence[Gone]
) -> BackgroundTask | None:
    """Nach dem Löschen; der Eintrag ist dann schon weg, ein Fehler hier darf die Antwort nicht
    verhindern. Er landet im Log, die Verweise zeigt weiter die Pflege der Anwendungen."""
    if followups is None:
        return None
    try:
        return followups.after_delete(request, gone)
    except Exception as exc:
        logger.error("Folgeaufgaben: Anlegen (%s)", type(exc).__name__)
        return None
