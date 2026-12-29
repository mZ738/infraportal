"""Automic: gemeldete Prüfungen des Monitorings, die zu einem Job gehören können.

Ein Skript, das ein Job startet, kann seinen Stand selbst beim Portal melden (Monitoring →
Gemeldete Prüfungen). Fällt der Job weg, bleibt die Meldung aus und die Prüfung gilt als
veraltet. Die Rückfrage beim Löschen bietet deshalb Prüfungen mit passendem Namen an. Eine feste
Verbindung gibt es nicht, darum entscheidet der Benutzer. Die Anwendungen kennen einander nicht:
Die Oberfläche reicht die Prüfungen herein (``web/automic_bridge.py``).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Protocol

from starlette.requests import Request

from ..repository import Session

MIN_LENGTH = 5
"""Kürzere Namen stecken zufällig in anderen und zählen nur bei Gleichheit."""


@dataclass(frozen=True)
class ReportedCheck:
    id: int
    name: str
    state: str
    """Stand in Worten, wie ihn das Monitoring zeigt."""


class ReportedChecks(Protocol):
    def all(self, session: Session) -> Sequence[ReportedCheck]:
        """Prüfungen, die dieser Benutzer löschen darf; sonst keine."""
        ...

    def delete(self, request: Request, session: Session, check_ids: Iterable[int]) -> int:
        """Löscht sie mit Eintrag im Änderungsprotokoll; Zahl der gelöschten."""
        ...


def _plain(text: str) -> str:
    return re.sub(r"[\W_]+", "", text.casefold())


def _belongs(job: str, check: str) -> bool:
    """Gleicher Name ohne Trennzeichen, auch ohne den Vorsatz des Typs („JOBS.“), oder einer
    steckt im anderen."""
    other = _plain(check)
    _, _, rest = job.partition(".")
    for own in {_plain(job), _plain(rest)}:
        if own and own == other:
            return True
        if min(len(own), len(other)) >= MIN_LENGTH and (own in other or other in own):
            return True
    return False


def matching(jobs: Iterable[str], checks: Iterable[ReportedCheck]) -> list[ReportedCheck]:
    names = list(jobs)
    return [check for check in checks if any(_belongs(name, check.name) for name in names)]
