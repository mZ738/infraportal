"""Wiederkehrende Aufgaben: die nächste Fälligkeit (seit 3.47.0, Stufe 4, docs/aufgaben.md).

Wiederholung
täglich, wöchentlich oder monatlich; beim Erledigen entsteht die nächste Aufgabe mit neuer
Fälligkeit. Seit 3.72.0 dazu werktags, alle zwei Wochen und jährlich.

Zwei Takte tragen ihre Regel im Wert: ``wochentag:2:1`` ist der zweite Dienstag im Monat
(1 bis 4 oder 5 = letzter, Wochentag 0 = Montag), ``patchday:3`` der Patchday plus drei Tage.
Sie bestimmen ihren Tag selbst (``sets_day``); alle übrigen hängen an der alten Fälligkeit.
Hier steht nur die Rechnung mit dem Datum; angelegt wird die Folgeaufgabe in
``services/recurrence.py`` in derselben Transaktion wie das Erledigen.

Gerechnet wird mit Kalendertagen (``date``), nie mit Uhrzeiten: Die Zeitumstellung verschiebt
keinen Takt. Welcher Tag „heute“ ist, bestimmt der Aufrufer in der Anzeige-Zeitzone des Portals.
"""

from __future__ import annotations

import calendar
import re
from collections.abc import Mapping
from datetime import date, timedelta

from ..monthrules import (
    MAX_OFFSET_DAYS,
    next_after,
    nth_text,
    nth_weekday,
    patchday,
    patchday_text,
)

RECUR_NONE = ""
RECUR_DAILY = "taeglich"
RECUR_WEEKLY = "woechentlich"
RECUR_MONTHLY = "monatlich"
# Seit 3.72.0. Die Werte stehen auch in der Bedingung der Spalten
# tasks.recurrence und task_templates.recurrence (db.py, _RECURRENCE_CHECK_RULES): ein weiterer
# Takt braucht eine Migration.
RECUR_WEEKDAYS = "werktags"
RECUR_BIWEEKLY = "zweiwoechentlich"
RECUR_QUARTERLY = "vierteljaehrlich"
RECUR_HALFYEARLY = "halbjaehrlich"
RECUR_YEARLY = "jaehrlich"
RECUR_NTH = "wochentag"
RECUR_PATCHDAY = "patchday"
# Reihenfolge der Auswahl im Formular: vom kürzesten zum längsten Abstand.
RECURRENCE_TITLES = {
    RECUR_NONE: "keine",
    RECUR_DAILY: "täglich",
    RECUR_WEEKDAYS: "werktags (Mo bis Fr)",
    RECUR_WEEKLY: "wöchentlich",
    RECUR_BIWEEKLY: "alle zwei Wochen",
    RECUR_MONTHLY: "monatlich",
    RECUR_NTH: "monatlich an einem Wochentag",
    RECUR_PATCHDAY: "monatlich nach dem Patchday",
    RECUR_QUARTERLY: "vierteljährlich",
    RECUR_HALFYEARLY: "halbjährlich",
    RECUR_YEARLY: "jährlich",
}
RULE_FIELDS = ("recurrence_nth", "recurrence_weekday", "recurrence_offset")
"""Felder der Formulare neben ``recurrence``; sie zählen nur beim Takt, zu dem sie gehören."""
_NTH_VALUE = re.compile(r"wochentag:([1-5]):([0-6])", re.ASCII)
_PATCHDAY_VALUE = re.compile(r"patchday:([0-9]|1[0-9]|2[0-7])", re.ASCII)


def sets_day(recurrence: str) -> bool:
    """Bestimmt der Takt seinen Tag im Monat selbst (Wochentag, Patchday)?"""
    return recurrence.partition(":")[0] in (RECUR_NTH, RECUR_PATCHDAY)


def rule_day(recurrence: str, year: int, month: int) -> date | None:
    """Termin eines Takts mit eigener Regel in einem Monat (beim Patchday plus Tage auch im
    Monat danach)."""
    if found := _NTH_VALUE.fullmatch(recurrence):
        return nth_weekday(year, month, int(found[1]), int(found[2]))
    if found := _PATCHDAY_VALUE.fullmatch(recurrence):
        return patchday(year, month) + timedelta(days=int(found[1]))
    raise ValueError(f"Unbekannte Wiederholung: {recurrence!r}")


def recurrence_title(recurrence: str) -> str:
    """Name des Takts zur Anzeige, bei eigener Regel ausgeschrieben („am zweiten Dienstag im
    Monat“, „Patchday + 3 Tage“)."""
    if found := _NTH_VALUE.fullmatch(recurrence):
        return f"am {nth_text(int(found[1]), int(found[2]))}"
    if found := _PATCHDAY_VALUE.fullmatch(recurrence):
        return patchday_text(int(found[1]))
    return RECURRENCE_TITLES.get(recurrence, recurrence)


def recurrence_from(fields: Mapping[str, str]) -> str:
    """Der Takt aus dem Formular. Ein unbekannter gilt als „keine“, eine unvollständige Regel
    ist ein ValueError."""
    kind = fields["recurrence"]
    if kind not in RECURRENCE_TITLES:
        return RECUR_NONE
    if kind == RECUR_NTH:
        value = f"{kind}:{fields['recurrence_nth']}:{fields['recurrence_weekday']}"
        if not _NTH_VALUE.fullmatch(value):
            raise ValueError("Bitte Woche und Wochentag wählen.")
        return value
    if kind == RECUR_PATCHDAY:
        value = f"{kind}:{fields['recurrence_offset'].strip() or '0'}"
        if not _PATCHDAY_VALUE.fullmatch(value):
            raise ValueError(f"Bitte 0 bis {MAX_OFFSET_DAYS} Tage nach dem Patchday angeben.")
        return value
    return kind


def recurrence_fields(recurrence: str) -> dict[str, str]:
    """Umkehrung von ``recurrence_from``: Werte für das Formular."""
    kind, *parts = recurrence.split(":")
    values = {"recurrence": kind, "recurrence_nth": "1", "recurrence_weekday": "0"}
    values["recurrence_offset"] = parts[0] if kind == RECUR_PATCHDAY else "0"
    if kind == RECUR_NTH:
        values["recurrence_nth"], values["recurrence_weekday"] = parts
    return values


def first_due(recurrence: str, today: date) -> date:
    """Erste Fälligkeit eines Takts mit eigener Regel: heute oder der nächste Termin danach."""
    return next_after(today - timedelta(days=1), lambda y, m: rule_day(recurrence, y, m))


def month_day(year: int, month: int, day: int) -> date:
    """Der Tag im Monat, gekürzt auf dessen letzten Tag (31. im Februar → 28. oder 29.)."""
    return date(year, month, min(day, calendar.monthrange(year, month)[1]))


def _months_later(due: date, months: int, day: int) -> date:
    index = due.year * 12 + (due.month - 1) + months
    return month_day(index // 12, index % 12 + 1, day)


# Tage zwischen zwei Terminen bei festem Abstand.
_STEP_DAYS = {RECUR_DAILY: 1, RECUR_WEEKLY: 7, RECUR_BIWEEKLY: 14}
# Monate zwischen zwei Terminen.
_STEP_MONTHS = {RECUR_MONTHLY: 1, RECUR_QUARTERLY: 3, RECUR_HALFYEARLY: 6, RECUR_YEARLY: 12}
# Takte, die sich den gewünschten Tag im Monat merken (tasks.recurrence_day).
ANCHORED = frozenset(_STEP_MONTHS)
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

    Ein Takt mit eigener Regel (``sets_day``) nimmt den ersten Termin der Regel nach der alten
    Fälligkeit und nach heute.
    """
    if sets_day(recurrence):
        return next_after(max(due, today), lambda y, m: rule_day(recurrence, y, m))
    if recurrence == RECUR_WEEKDAYS:
        found = max(due, today) + timedelta(days=1)
        while found.isoweekday() > _FRIDAY:
            found += timedelta(days=1)
        return found
    if every := _STEP_MONTHS.get(recurrence):
        day = month_anchor if month_anchor and 1 <= month_anchor <= 31 else due.day
        behind = (today.year - due.year) * 12 + (today.month - due.month)
        months = max(1, behind // every) * every
        found = _months_later(due, months, day)
        while found <= today:
            months += every
            found = _months_later(due, months, day)
        return found
    step = _STEP_DAYS.get(recurrence)
    if step is None:
        raise ValueError(f"Unbekannte Wiederholung: {recurrence!r}")
    behind = (today - due).days
    steps = max(1, behind // step + 1)
    return due + timedelta(days=steps * step)
