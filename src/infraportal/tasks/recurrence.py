"""Wiederkehrende Aufgaben: die nächste Fälligkeit (seit 3.47.0, Stufe 4, docs/aufgaben.md).

Wiederholung
täglich, wöchentlich oder monatlich; beim Erledigen entsteht die nächste Aufgabe mit neuer
Fälligkeit. Seit 3.72.0 dazu werktags, alle zwei Wochen und jährlich.
Hier steht nur die Rechnung mit dem Datum; angelegt wird die Folgeaufgabe in
``services/recurrence.py`` in derselben Transaktion wie das Erledigen.

Gerechnet wird mit Kalendertagen (``date``), nie mit Uhrzeiten: Die Zeitumstellung verschiebt
keinen Takt. Welcher Tag „heute“ ist, bestimmt der Aufrufer in der Anzeige-Zeitzone des Portals.
"""

from __future__ import annotations

import calendar
from datetime import date, timedelta

RECUR_NONE = ""
RECUR_DAILY = "taeglich"
RECUR_WEEKLY = "woechentlich"
RECUR_MONTHLY = "monatlich"
# Seit 3.72.0. Die Werte stehen auch in der Bedingung der Spalten
# tasks.recurrence und task_templates.recurrence (Migration 111): ein weiterer Takt braucht
# eine Migration.
RECUR_WEEKDAYS = "werktags"
RECUR_BIWEEKLY = "zweiwoechentlich"
RECUR_YEARLY = "jaehrlich"
# Reihenfolge der Auswahl im Formular: vom kürzesten zum längsten Abstand.
RECURRENCE_TITLES = {
    RECUR_NONE: "keine",
    RECUR_DAILY: "täglich",
    RECUR_WEEKDAYS: "werktags (Mo bis Fr)",
    RECUR_WEEKLY: "wöchentlich",
    RECUR_BIWEEKLY: "alle zwei Wochen",
    RECUR_MONTHLY: "monatlich",
    RECUR_YEARLY: "jährlich",
}


def month_day(year: int, month: int, day: int) -> date:
    """Der Tag im Monat, gekürzt auf dessen letzten Tag (31. im Februar → 28. oder 29.)."""
    return date(year, month, min(day, calendar.monthrange(year, month)[1]))


def _months_later(due: date, months: int, day: int) -> date:
    index = due.year * 12 + (due.month - 1) + months
    return month_day(index // 12, index % 12 + 1, day)


# Tage zwischen zwei Terminen bei festem Abstand.
_STEP_DAYS = {RECUR_DAILY: 1, RECUR_WEEKLY: 7, RECUR_BIWEEKLY: 14}
# Takte, die sich den gewünschten Tag im Monat merken (tasks.recurrence_day).
ANCHORED = frozenset({RECUR_MONTHLY, RECUR_YEARLY})
_FRIDAY = 5


def next_due(due: date, recurrence: str, today: date, month_anchor: int | None = None) -> date:
    """Fälligkeit der Folgeaufgabe: alte Fälligkeit plus Abstand, immer nach ``today``.

    Liegt das Ergebnis nicht nach heute (lange überfällig erledigt), geht es im selben Takt
    weiter, bis es das tut; so entsteht genau eine Folgeaufgabe und kein Stapel überfälliger.
    Der Takt hängt an der alten Fälligkeit, nicht am Tag des Erledigens. ``month_anchor`` ist
    der gewünschte Tag im Monat (31 bleibt 31, auch wenn ein kurzer Monat dazwischen lag; bei
    „jährlich“ bleibt 29 der 29.02. und fällt nur außerhalb der Schaltjahre auf den 28.02.).

    „werktags“ ist „täglich“ ohne Samstag und Sonntag: der nächste Tag von Montag bis Freitag
    nach der alten Fälligkeit und nach heute. Feiertage zählen nicht;
    das Portal kennt keinen Feiertagskalender.
    """
    if recurrence == RECUR_WEEKDAYS:
        found = max(due, today) + timedelta(days=1)
        while found.isoweekday() > _FRIDAY:
            found += timedelta(days=1)
        return found
    if recurrence == RECUR_YEARLY:
        day = month_anchor if month_anchor and 1 <= month_anchor <= 31 else due.day
        years = max(1, today.year - due.year)
        found = month_day(due.year + years, due.month, day)
        while found <= today:
            years += 1
            found = month_day(due.year + years, due.month, day)
        return found
    if recurrence == RECUR_MONTHLY:
        day = month_anchor if month_anchor and 1 <= month_anchor <= 31 else due.day
        months = max(1, (today.year - due.year) * 12 + (today.month - due.month))
        found = _months_later(due, months, day)
        while found <= today:
            months += 1
            found = _months_later(due, months, day)
        return found
    step = _STEP_DAYS.get(recurrence)
    if step is None:
        raise ValueError(f"Unbekannte Wiederholung: {recurrence!r}")
    behind = (today - due).days
    steps = max(1, behind // step + 1)
    return due + timedelta(days=steps * step)
