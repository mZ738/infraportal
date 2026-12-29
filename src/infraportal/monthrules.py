"""Regeln für Tage im Monat: der n-te Wochentag und der Patchday.

Gemeinsame Rechnung der Wartungsfenster (``monitoring/plans.py``), der wiederkehrenden Aufgaben
(``tasks/recurrence.py``) und der Beurteilung des Patchstands (``systems/patchstate.py``).
Anwendungen importieren einander nicht, deshalb steht sie hier.
"""

from __future__ import annotations

import calendar
from collections.abc import Callable, Iterator
from datetime import date, timedelta

WEEKDAYS = ("Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag")
LAST = 5
NTH = {1: "ersten", 2: "zweiten", 3: "dritten", 4: "vierten", LAST: "letzten"}
MAX_OFFSET_DAYS = 27
"""So viele Tage nach dem Patchday darf ein Termin höchstens liegen."""
PATCHDAY_WEEK = 2
"""Patchday ist der zweite Dienstag eines Monats (Microsoft „Update Tuesday“)."""


def nth_weekday(year: int, month: int, nth: int, weekday: int) -> date | None:
    """n-ter Wochentag (0 = Montag) eines Monats; 5 heißt der letzte. None: gibt es nicht."""
    days = [
        date(year, month, d)
        for d in range(1, calendar.monthrange(year, month)[1] + 1)
        if date(year, month, d).weekday() == weekday
    ]
    if nth == LAST:
        return days[-1]
    return days[nth - 1] if 1 <= nth <= len(days) else None


def patchday(year: int, month: int) -> date:
    # Jeder Monat hat einen zweiten Dienstag.
    return nth_weekday(year, month, PATCHDAY_WEEK, 1) or date(year, month, 8)


def months(first: date, last: date) -> Iterator[tuple[int, int]]:
    """Jahr und Monat von ``first`` bis ``last``, beide eingeschlossen."""
    year, month = first.year, first.month
    while (year, month) <= (last.year, last.month):
        yield year, month
        month += 1
        if month == 13:
            year, month = year + 1, 1


def previous_month(day: date) -> date:
    """Der Erste des Vormonats: Der Patchday plus Versatz kann in den Folgemonat fallen."""
    return (day.replace(day=1) - timedelta(days=1)).replace(day=1)


def next_after(after: date, day_of: Callable[[int, int], date | None]) -> date:
    """Der erste Termin nach ``after``; ``day_of`` nennt den Termin eines Monats."""
    for year, month in months(previous_month(after), after + timedelta(days=100)):
        found = day_of(year, month)
        if found is not None and found > after:
            return found
    raise ValueError("Die Regel hat in den nächsten Monaten keinen Termin.")


def nth_text(nth: int, weekday: int) -> str:
    """„zweiten Dienstag im Monat“, für „am …“."""
    return f"{NTH[nth]} {WEEKDAYS[weekday]} im Monat"


def patchday_text(offset: int) -> str:
    """„am Patchday“ oder „Patchday + 3 Tage“."""
    if not offset:
        return "am Patchday"
    return f"Patchday + {offset} {'Tag' if offset == 1 else 'Tage'}"
