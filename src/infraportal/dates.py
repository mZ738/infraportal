"""Datumseingaben im Portal: fest TT.MM.JJJJ (seit 3.41.1).

Bis 3.41.0 nutzten Formulare ``<input type="date">``; dessen Anzeige richtet sich nach der Sprache
des Browsers (englisch: MM/TT/JJJJ). Jetzt ein Textfeld mit festem Format. Angenommen wird
weiter auch JJJJ-MM-TT, damit alte Links und Lesezeichen (z. B. Filter im Änderungsprotokoll)
gültig bleiben.
"""

from __future__ import annotations

import re
from datetime import date, datetime

DAY_ERROR = "Datum als TT.MM.JJJJ"
MOMENT_ERROR = "Datum und Uhrzeit als TT.MM.JJJJ HH:MM"

_GERMAN = re.compile(r"(\d{1,2})\.(\d{1,2})\.(\d{4})")
_MOMENT = re.compile(r"(\S+)(?:\s+|T)(\d{1,2}):(\d{2})", re.ASCII)
_ISO = re.compile(r"\d{4}-\d{2}-\d{2}")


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


def parse_moment(raw: str) -> datetime:
    """„TT.MM.JJJJ HH:MM“ (Eingabe) oder „JJJJ-MM-TTTHH:MM“; Ortszeit ohne Zeitzone."""
    match = _MOMENT.fullmatch(raw.strip())
    if match:
        try:
            day = parse_day(match[1])
            return datetime(day.year, day.month, day.day, int(match[2]), int(match[3]))
        except ValueError:
            pass
    raise ValueError(MOMENT_ERROR)


def format_day(value: date | None) -> str:
    """Wert für das Eingabefeld: TT.MM.JJJJ, leer ohne Datum."""
    return value.strftime("%d.%m.%Y") if value else ""


def field_day(raw: str) -> str:
    """Eingabe für die Wiederanzeige: gültig → TT.MM.JJJJ, sonst unverändert (mit Fehler)."""
    try:
        return format_day(parse_day(raw)) if raw.strip() else ""
    except ValueError:
        return raw
