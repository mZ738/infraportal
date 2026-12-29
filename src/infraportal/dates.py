"""Datums- und Zeiteingaben im Portal: fest TT.MM.JJJJ und HH:MM mit 24 Stunden.

Die eigenen Felder des Browsers für Datum und Uhrzeit richten sich nach dessen Sprache (englisch:
MM/TT/JJJJ, AM/PM). Deshalb Textfelder mit festem Format (Makros in ``templates/_form.html``).
Angenommen wird auch JJJJ-MM-TT und JJJJ-MM-TTTHH:MM, damit alte Links und Lesezeichen (z. B.
Filter im Änderungsprotokoll) gültig bleiben.
"""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, time, tzinfo

DAY_ERROR = "Datum als TT.MM.JJJJ"
CLOCK_ERROR = "Uhrzeit als HH:MM, von 00:00 bis 23:59"
MOMENT_ERROR = "Datum und Uhrzeit als TT.MM.JJJJ HH:MM"

_GERMAN = re.compile(r"(\d{1,2})\.(\d{1,2})\.(\d{4})")
_ISO = re.compile(r"\d{4}-\d{2}-\d{2}")
_CLOCK = re.compile(r"(\d{1,2}):(\d{2})(?::00)?")
_MOMENT = re.compile(r"([\d.-]{8,10})(?:T|,?\s{1,5})([\d:]{4,8})")


def parse_day(raw: str) -> date:
    """TT.MM.JJJJ (Eingabe) oder JJJJ-MM-TT (alte Links, Formulare bis 3.41.0)."""
    text = raw.strip()
    try:
        if _ISO.fullmatch(text):
            return date.fromisoformat(text)
        match = _GERMAN.fullmatch(text)
        if match:
            day, month, year = (int(group) for group in match.groups())
            return date(year, month, day)
    except ValueError:
        pass
    raise ValueError(DAY_ERROR)


def format_day(value: date | None) -> str:
    """Wert für das Eingabefeld: TT.MM.JJJJ, leer ohne Datum."""
    return value.strftime("%d.%m.%Y") if value else ""


def field_day(raw: str) -> str:
    """Eingabe für die Wiederanzeige: gültig → TT.MM.JJJJ, sonst unverändert (mit Fehler)."""
    try:
        return format_day(parse_day(raw)) if raw.strip() else ""
    except ValueError:
        return raw


def parse_clock(raw: str) -> time:
    """HH:MM mit 24 Stunden, auch 7:30; 24:00 gibt es nicht (der Tag endet mit 23:59)."""
    match = _CLOCK.fullmatch(raw.strip())
    if match:
        hour, minute = int(match.group(1)), int(match.group(2))
        if hour < 24 and minute < 60:
            return time(hour, minute)
    raise ValueError(CLOCK_ERROR)


def format_clock(value: time | None) -> str:
    """Wert für das Eingabefeld: HH:MM, leer ohne Uhrzeit."""
    return value.strftime("%H:%M") if value else ""


def field_clock(raw: str) -> str:
    """Eingabe für die Wiederanzeige: gültig → HH:MM, sonst unverändert (mit Fehler)."""
    try:
        return format_clock(parse_clock(raw)) if raw.strip() else ""
    except ValueError:
        return raw


def parse_moment(raw: str, zone: tzinfo) -> datetime:
    """TT.MM.JJJJ HH:MM (oder JJJJ-MM-TTTHH:MM) als Ortszeit in ``zone``.

    In den Nächten der Umstellung wie überall im Portal (``fold`` = 0): Eine doppelte Uhrzeit
    meint die erste, eine übersprungene die Zeit eine Stunde später.
    """
    match = _MOMENT.fullmatch(raw.strip())
    if match:
        try:
            return datetime.combine(parse_day(match.group(1)), parse_clock(match.group(2)), zone)
        except ValueError:
            pass
    raise ValueError(MOMENT_ERROR)


def format_moment(value: datetime | None, zone: tzinfo) -> str:
    """Wert für das Eingabefeld: TT.MM.JJJJ HH:MM in ``zone``, leer ohne Zeitpunkt."""
    return value.astimezone(zone).strftime("%d.%m.%Y %H:%M") if value else ""


def field_moment(raw: str) -> str:
    """Eingabe für die Wiederanzeige: gültig → TT.MM.JJJJ HH:MM, sonst unverändert."""
    try:
        return parse_moment(raw, UTC).strftime("%d.%m.%Y %H:%M") if raw.strip() else ""
    except ValueError:
        return raw
