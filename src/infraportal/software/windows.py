"""Installationsfenster je Umgebung des Servers (seit 3.45.0).

Je Umgebung ein Fenster unter Verwaltung → Software,
beim Auftrag „im nächsten Fenster“ (Vorgabe), „um Datum/Uhrzeit“ oder „sofort“ (nur Admins).

Schreibweise, eine Zeile je Umgebung::

    Produktion: Mo-Fr 18:00-06:00; Sa-So
    Test: jederzeit
    *: Mo-Fr 20:00-22:00

- Regeln durch ``;`` getrennt; Tage ``Mo`` … ``So``, Bereiche wie ``Mo-Fr`` oder ``Sa-So`` und
  ``täglich``. Ohne Uhrzeit gilt der ganze Tag.
- Endet die Zeit vor oder bei ihrem Beginn, reicht sie in den nächsten Tag: ``Mo-Fr 18:00-06:00``
  geht von Montag 18 Uhr bis Dienstag 6 Uhr und so weiter bis Samstag 6 Uhr.
- ``*`` gilt für alle übrigen Umgebungen und für Server ohne Umgebung. Fehlt auch ``*``, ist für
  diese Server jederzeit Fenster (wie bis 3.44).
- Kommas sind nicht erlaubt: Listen der Einstellungen speichert das Portal kommagetrennt.

Die Zeiten gelten in der Zeitzone der Anzeige (``DISPLAY_TIMEZONE``).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, tzinfo

DAYS = ("Mo", "Di", "Mi", "Do", "Fr", "Sa", "So")
_DAY_INDEX = {name.casefold(): index for index, name in enumerate(DAYS)}
WEEK_MINUTES = 7 * 24 * 60
OTHER = "*"
"""Fenster aller Umgebungen ohne eigene Zeile und der Server ohne Umgebung."""
ALWAYS = "jederzeit"
MAX_WAIT = timedelta(hours=72)
"""So weit darf ein Start in der Zukunft liegen: Das Passwort lebt nur
im Speicher des Portals und ist nach einem Neustart weg."""

_TIME = re.compile(r"^([01]?\d|2[0-4]):([0-5]\d)$")
_LINE = re.compile(r"^([^:]+):(.+)$")


class WindowError(ValueError):
    """Ungültige Schreibweise; die Meldung nennt die Stelle."""


@dataclass(frozen=True)
class InstallWindow:
    text: str
    """Wie eingegeben, für die Anzeige."""
    intervals: tuple[tuple[int, int], ...] = ()
    """Minuten der Woche ab Montag 0:00, Ende ausschließlich und höchstens ``WEEK_MINUTES``.
    Leer = jederzeit."""

    @property
    def always(self) -> bool:
        return not self.intervals

    def _minute(self, local: datetime) -> int:
        return local.weekday() * 1440 + local.hour * 60 + local.minute

    def contains(self, moment: datetime, zone: tzinfo) -> bool:
        if self.always:
            return True
        minute = self._minute(moment.astimezone(zone))
        return any(start <= minute < end for start, end in self.intervals)

    def next_start(self, moment: datetime, zone: tzinfo) -> datetime:
        """Frühester Zeitpunkt ab ``moment`` (UTC), der im Fenster liegt."""
        if self.contains(moment, zone):
            return moment
        local = moment.astimezone(zone)
        minute = self._minute(local)
        week_start = (local - timedelta(minutes=minute)).replace(second=0, microsecond=0)
        candidates = [start for start, _ in self.intervals if start > minute]
        offset = min(candidates) if candidates else min(s for s, _ in self.intervals) + WEEK_MINUTES
        # Wanduhrzeit in der Zone; über einen Wechsel der Sommerzeit hinweg rechnet ZoneInfo die
        # passende UTC-Zeit selbst.
        naive = week_start.replace(tzinfo=None) + timedelta(minutes=offset)
        return naive.replace(tzinfo=zone).astimezone(UTC)


ANYTIME = InstallWindow(ALWAYS)


def _days(token: str, where: str) -> list[int]:
    word = token.casefold()
    if word in ("täglich", "taeglich"):
        return list(range(7))
    if "-" in word:
        first, _, last = word.partition("-")
        if first not in _DAY_INDEX or last not in _DAY_INDEX:
            raise WindowError(f"{where}: Tage „{token}“ unbekannt (Mo, Di, Mi, Do, Fr, Sa, So)")
        start, end = _DAY_INDEX[first], _DAY_INDEX[last]
        return list(range(start, end + 1)) if start <= end else [*range(start, 7), *range(end + 1)]
    if word not in _DAY_INDEX:
        raise WindowError(f"{where}: Tag „{token}“ unbekannt (Mo, Di, Mi, Do, Fr, Sa, So)")
    return [_DAY_INDEX[word]]


def _clock(text: str, where: str) -> int:
    match = _TIME.match(text)
    if not match or (match.group(1) == "24" and match.group(2) != "00"):
        raise WindowError(f"{where}: Uhrzeit „{text}“ ungültig (HH:MM, 00:00 bis 24:00)")
    return int(match.group(1)) * 60 + int(match.group(2))


def _merge(raw: Iterable[tuple[int, int]]) -> tuple[tuple[int, int], ...]:
    """Bereiche über das Wochenende hinaus teilen, sortieren und zusammenlegen."""
    pieces: list[tuple[int, int]] = []
    for start, end in raw:
        if end > WEEK_MINUTES:
            pieces.extend([(start, WEEK_MINUTES), (0, end - WEEK_MINUTES)])
        else:
            pieces.append((start, end))
    merged: list[tuple[int, int]] = []
    for start, end in sorted(pieces):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return tuple(merged)


def parse_window(text: str, where: str = "Fenster") -> InstallWindow:
    text = " ".join(text.split())
    if not text:
        raise WindowError(f"{where}: keine Regel")
    if text.casefold() == ALWAYS:
        return InstallWindow(ALWAYS)
    raw: list[tuple[int, int]] = []
    for rule in (part.strip() for part in text.split(";")):
        if not rule:
            continue
        day_text, _, time_text = rule.partition(" ")
        days = _days(day_text, where)
        if time_text:
            begin_text, dash, end_text = time_text.replace(" ", "").partition("-")
            if not dash:
                raise WindowError(f"{where}: Zeit „{time_text}“ als HH:MM-HH:MM angeben")
            begin, end = _clock(begin_text, where), _clock(end_text, where)
            length = end - begin if end > begin else end + 1440 - begin
        else:
            begin, length = 0, 1440
        raw.extend((day * 1440 + begin, day * 1440 + begin + length) for day in days)
    if not raw:
        raise WindowError(f"{where}: keine Regel")
    intervals = _merge(raw)
    if intervals == ((0, WEEK_MINUTES),):
        return InstallWindow(text)
    return InstallWindow(text, intervals)


def parse_windows(lines: Iterable[str]) -> dict[str, InstallWindow]:
    """Eine Zeile je Umgebung, ``Umgebung: Regeln``; Umgebungen ohne Groß-/Kleinschreibung."""
    windows: dict[str, InstallWindow] = {}
    for number, line in enumerate((line.strip() for line in lines), start=1):
        if not line:
            continue
        match = _LINE.match(line)
        if not match:
            raise WindowError(f"Zeile {number}: als „Umgebung: Regeln“ angeben")
        name = match.group(1).strip()
        key = name.casefold()
        if key in windows:
            raise WindowError(f"Zeile {number}: Umgebung „{name}“ steht doppelt")
        windows[key] = parse_window(match.group(2), f"Zeile {number} ({name})")
    return windows


def window_for(windows: Mapping[str, InstallWindow], environment: str) -> InstallWindow:
    key = environment.strip().casefold()
    if key and key in windows:
        return windows[key]
    return windows.get(OTHER, ANYTIME)
