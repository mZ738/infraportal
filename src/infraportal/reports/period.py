"""Zeitraum eines Berichts: ein Monat oder eine Kalenderwoche (seit 3.27.0)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, timedelta

MONTHS_BACK = 12
WEEKS_BACK = 12
MONTH = "monat"
WEEK = "woche"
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


@dataclass(frozen=True)
class Period:
    kind: str
    """MONTH oder WEEK."""
    key: str
    """``JJJJ-MM`` bzw. ``JJJJ-Www`` (ISO-Woche, Montag bis Sonntag)."""
    first: date
    last: date
    """Letzter Tag, höchstens heute."""
    running: bool
    """Der Zeitraum ist noch nicht zu Ende."""

    @property
    def name(self) -> str:
        return "Monatsbericht" if self.kind == MONTH else "Wochenbericht"

    @property
    def title(self) -> str:
        if self.kind == MONTH:
            year, number = self.key.split("-")
            return f"{MONTH_NAMES[int(number) - 1]} {year}"
        year, week = self.key.split("-W")
        return f"KW {int(week)}/{year}"

    @property
    def noun(self) -> str:
        """Für Sätze: „im Monat“, „in der Woche“."""
        return "im Monat" if self.kind == MONTH else "in der Woche"

    @property
    def end_noun(self) -> str:
        return "am Monatsende" if self.kind == MONTH else "am Ende der Woche"

    @property
    def start_noun(self) -> str:
        return "zu Monatsbeginn" if self.kind == MONTH else "zu Wochenbeginn"

    @property
    def query(self) -> str:
        return f"{'month' if self.kind == MONTH else 'week'}={self.key}"


def month_period(key: str, today: date) -> Period | None:
    parts = key.split("-")
    if len(parts) != 2 or not all(part.isascii() and part.isdigit() for part in parts):
        return None
    year, number = int(parts[0]), int(parts[1])
    if not (2000 <= year <= 2100 and 1 <= number <= 12):
        return None
    first = date(year, number, 1)
    if first > today:
        return None
    end = date(year + (number == 12), number % 12 + 1, 1) - timedelta(days=1)
    return Period(MONTH, f"{year:04d}-{number:02d}", first, min(end, today), end >= today)


def week_period(key: str, today: date) -> Period | None:
    year_text, separator, week_text = key.partition("-W")
    if not separator or not (year_text + week_text).isascii():
        return None
    if not (year_text.isdigit() and week_text.isdigit()) or len(week_text) > 2:
        return None
    try:
        first = date.fromisocalendar(int(year_text), int(week_text), 1)
    except ValueError:
        return None
    if first > today or not 2000 <= first.year <= 2100:
        return None
    end = first + timedelta(days=6)
    year, week, _ = first.isocalendar()
    return Period(WEEK, f"{year:04d}-W{week:02d}", first, min(end, today), end >= today)


def recent_months(today: date) -> list[Period]:
    found: list[Period] = []
    year, number = today.year, today.month
    for _ in range(MONTHS_BACK):
        period = month_period(f"{year:04d}-{number:02d}", today)
        if period is not None:
            found.append(period)
        year, number = (year - 1, 12) if number == 1 else (year, number - 1)
    return found


def recent_weeks(today: date) -> list[Period]:
    found: list[Period] = []
    monday = today - timedelta(days=today.weekday())
    for back in range(WEEKS_BACK):
        year, week, _ = (monday - timedelta(weeks=back)).isocalendar()
        period = week_period(f"{year:04d}-W{week:02d}", today)
        if period is not None:
            found.append(period)
    return found


@dataclass(frozen=True)
class PeriodNav:
    """Was die Auswahl im Kopf eines Berichts braucht (seit 3.30.0): früher, später, die
    wählbaren Zeiträume derselben Art und der Wechsel zwischen Monat und Woche."""

    older: Period | None
    newer: Period | None
    choices: tuple[Period, ...]
    month: Period
    """Der Monat, zu dem „Monat“ führt: der gezeigte oder der, in dem die Woche endet."""
    week: Period
    """Die Woche, zu der „Woche“ führt: die gezeigte oder die, in der der Monat endet."""


def period_nav(period: Period, today: date) -> PeriodNav:
    months, weeks = recent_months(today), recent_weeks(today)
    same = months if period.kind == MONTH else weeks
    index = next((i for i, item in enumerate(same) if item.key == period.key), 0)
    month = next((m for m in months if m.first <= period.last <= m.last), months[0])
    week = next((w for w in weeks if w.first <= period.last <= w.last), weeks[0])
    return PeriodNav(
        older=same[index + 1] if index + 1 < len(same) else None,
        newer=same[index - 1] if index > 0 else None,
        choices=tuple(same),
        month=period if period.kind == MONTH else month,
        week=period if period.kind == WEEK else week,
    )


def read_period(query: Mapping[str, str], today: date) -> Period:
    """Der gewünschte Zeitraum; alles Unbekannte führt zum laufenden Monat. Wählbar sind nur
    die letzten zwölf Monate und Wochen."""
    months, weeks = recent_months(today), recent_weeks(today)
    week = query.get("week", "")
    if week:
        chosen = next((period for period in weeks if period.key == week), None)
        if chosen is not None:
            return chosen
    month = query.get("month", "")
    chosen = next((period for period in months if period.key == month), None)
    return chosen or months[0]
