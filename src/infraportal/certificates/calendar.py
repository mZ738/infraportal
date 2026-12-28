"""Kalender der Abläufe (seit 3.68.0): Monatsraster, Zeitstrahl über zwölf Monate, ICS-Termine.

Ein Zertifikat steht an dem Tag, an dem es abläuft, in der Zeitzone der Anzeige. Archivierte
Zertifikate stehen nicht im Kalender; sie sind ersetzt oder werden nicht mehr gebraucht.
"""

from __future__ import annotations

import calendar
import re
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from zoneinfo import ZoneInfo

from ..calendarfeed import AllDayEvent
from ..team_term import TERM
from .repository import CertificateRecord

MONTH_NAMES = (
    "Januar",
    "Februar",
    "März",
    "April",
    "Mai",
    "Juni",
    "Juli",
    "August",
    "September",
    "Oktober",
    "November",
    "Dezember",
)
WEEKDAYS = ("Mo", "Di", "Mi", "Do", "Fr", "Sa", "So")
STRIP_MONTHS = 12

_MONTH = re.compile(r"^(\d{4})-(\d{2})$")


def expiry_day(certificate: CertificateRecord, tz: ZoneInfo) -> date:
    return certificate.not_after.astimezone(tz).date()


def parse_month(raw: str | None, today: date) -> date:
    """Erster Tag des Monats aus „JJJJ-MM“; ohne oder mit ungültiger Angabe der laufende."""
    match = _MONTH.fullmatch((raw or "").strip())
    if match:
        year, month = int(match[1]), int(match[2])
        if 2000 <= year <= 2100 and 1 <= month <= 12:
            return date(year, month, 1)
    return today.replace(day=1)


def add_months(month: date, count: int) -> date:
    index = month.year * 12 + month.month - 1 + count
    return date(index // 12, index % 12 + 1, 1)


def month_key(month: date) -> str:
    return f"{month:%Y-%m}"


def month_title(month: date) -> str:
    return f"{MONTH_NAMES[month.month - 1]} {month.year}"


@dataclass(frozen=True)
class DayCell:
    day: date
    in_month: bool
    today: bool
    certificates: tuple[CertificateRecord, ...]


def month_grid(
    certificates: Iterable[CertificateRecord], month: date, today: date, tz: ZoneInfo
) -> list[list[DayCell]]:
    """Wochen von Montag bis Sonntag; Tage der Nachbarmonate ohne Einträge."""
    by_day: dict[date, list[CertificateRecord]] = {}
    for certificate in certificates:
        day = expiry_day(certificate, tz)
        if day.year == month.year and day.month == month.month:
            by_day.setdefault(day, []).append(certificate)
    weeks = calendar.Calendar(firstweekday=0).monthdatescalendar(month.year, month.month)
    return [
        [
            DayCell(
                day,
                day.month == month.month,
                day == today,
                tuple(sorted(by_day.get(day, ()), key=lambda c: (c.display_name.casefold(), c.id)))
                if day.month == month.month
                else (),
            )
            for day in week
        ]
        for week in weeks
    ]


@dataclass(frozen=True)
class StripBar:
    """Ein Monat des Zeitstrahls, mit fertig berechneter Säule (SVG, ohne Stilangaben)."""

    month: date
    count: int
    x: float
    path: str
    label_y: float
    selected: bool

    @property
    def key(self) -> str:
        return month_key(self.month)

    @property
    def short(self) -> str:
        return f"{MONTH_NAMES[self.month.month - 1][:3]} {self.month:%y}"

    @property
    def title(self) -> str:
        return month_title(self.month)


STRIP_SLOT = 56
STRIP_BAR = 36
STRIP_TOP = 22
STRIP_PLOT = 90
STRIP_HEIGHT = STRIP_TOP + STRIP_PLOT + 24
STRIP_WIDTH = STRIP_SLOT * STRIP_MONTHS
STRIP_BASE = STRIP_TOP + STRIP_PLOT


def _bar_path(x: float, top: float, width: float, base: float) -> str:
    """Säule mit gerundeten oberen Ecken, unten bündig auf der Grundlinie."""
    radius = min(4.0, width / 2, base - top)
    return (
        f"M{x:.1f},{base:.1f} V{top + radius:.1f}"
        f" Q{x:.1f},{top:.1f} {x + radius:.1f},{top:.1f}"
        f" H{x + width - radius:.1f}"
        f" Q{x + width:.1f},{top:.1f} {x + width:.1f},{top + radius:.1f}"
        f" V{base:.1f} Z"
    )


def year_strip(
    certificates: Iterable[CertificateRecord], start: date, selected: date, tz: ZoneInfo
) -> list[StripBar]:
    """Abläufe je Monat für zwölf Monate ab ``start`` (erster Tag eines Monats)."""
    counts = Counter(expiry_day(certificate, tz).replace(day=1) for certificate in certificates)
    months = [add_months(start, offset) for offset in range(STRIP_MONTHS)]
    peak = max((counts[month] for month in months), default=0)
    bars: list[StripBar] = []
    for index, month in enumerate(months):
        count = counts[month]
        x = index * STRIP_SLOT + (STRIP_SLOT - STRIP_BAR) / 2
        height = (STRIP_PLOT * count / peak) if peak and count else 0.0
        height = max(height, 3.0) if count else 0.0
        top = STRIP_BASE - height
        bars.append(
            StripBar(
                month,
                count,
                x,
                _bar_path(x, top, STRIP_BAR, STRIP_BASE) if count else "",
                top - 6,
                month == selected,
            )
        )
    return bars


def events(
    certificates: Sequence[CertificateRecord], tz: ZoneInfo, link: str | None, host: str
) -> list[AllDayEvent]:
    """Je Zertifikat ein ganztägiger Termin am Ablauftag.

    ``link`` ist der absolute Anfang der Detail-Links (BASE_URL), ``host`` macht die UID eindeutig.
    """
    result: list[AllDayEvent] = []
    for certificate in certificates:
        meta = certificate.metadata
        lines = [f"Läuft ab: {certificate.not_after.astimezone(tz):%d.%m.%Y %H:%M}"]
        for label, value in (
            ("Server / System", meta.system),
            (TERM.one, meta.team),
            ("Erneuerung", meta.renewal),
            ("Aussteller", certificate.issuer_common_name or certificate.issuer),
        ):
            if value:
                lines.append(f"{label}: {value}")
        url = f"{link}/certificates/{certificate.id}" if link else ""
        result.append(
            AllDayEvent(
                uid=f"zertifikat-{certificate.id}-{certificate.fingerprint_sha256[:16]}@{host}",
                day=expiry_day(certificate, tz),
                summary=f"Zertifikat läuft ab: {certificate.display_name}",
                description="\n".join(lines),
                url=url,
            )
        )
    return result


def is_current(certificate: CertificateRecord, today: date, tz: ZoneInfo) -> bool:
    """Für das Abo: nicht archiviert und höchstens 90 Tage abgelaufen."""
    return not certificate.archived and (today - expiry_day(certificate, tz)).days <= 90


def now_local(now: datetime, tz: ZoneInfo) -> date:
    return now.astimezone(tz).date()
