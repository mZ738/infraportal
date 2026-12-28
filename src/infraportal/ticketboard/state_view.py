"""Tickets je Status und Projekt: was Seite und Bericht daraus zeigen (seit 3.28.0)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

from .states import (
    COMPLETED,
    OPEN_CATEGORIES,
    REMOVED,
    StateCount,
    StateRepository,
    category_order,
    category_title,
)

SPARK_WIDTH, SPARK_HEIGHT, SPARK_PAD = 160, 32, 3
HISTORY_DAYS = 30


def spark_points(values: list[int]) -> str:
    """Linie der Werte im Kasten SPARK_WIDTH mal SPARK_HEIGHT, zwischen niedrigstem und höchstem
    Wert; leer bei weniger als zwei Werten."""
    if len(values) < 2:
        return ""
    low, high = min(values), max(values)
    span = (high - low) or 1
    width, height = SPARK_WIDTH - 2 * SPARK_PAD, SPARK_HEIGHT - 2 * SPARK_PAD
    step = width / (len(values) - 1)
    return " ".join(
        f"{SPARK_PAD + index * step:.1f},{SPARK_PAD + height * (1 - (value - low) / span):.1f}"
        for index, value in enumerate(values)
    )


@dataclass(frozen=True)
class StateRow:
    """Ein Zustand eines Projekts mit seinem Verlauf."""

    now: StateCount
    week_ago: int | None
    month_ago: int | None
    low: int
    high: int
    points: str
    days: int

    @property
    def category_title(self) -> str:
        return category_title(self.now.category)

    @property
    def is_open(self) -> bool:
        return self.now.category in OPEN_CATEGORIES


def _at(values: list[tuple[date, int]], wanted: date) -> int | None:
    """Der Wert am gewünschten Tag oder der letzte davor; None ohne einen solchen."""
    found = [value for day, value in values if day <= wanted]
    return found[-1] if found else None


def project_rows(repository: StateRepository, project: str, day: date) -> list[StateRow]:
    series = repository.series(project, day - timedelta(days=HISTORY_DAYS), day)
    rows = []
    for count in repository.on(day, project):
        values = series.get(count.state, [])
        numbers = [value for _, value in values]
        rows.append(
            StateRow(
                now=count,
                week_ago=_at(values, day - timedelta(days=7)),
                month_ago=_at(values, day - timedelta(days=HISTORY_DAYS)),
                low=min(numbers, default=count.count),
                high=max(numbers, default=count.count),
                points=spark_points(numbers),
                days=len(numbers),
            )
        )
    return rows


@dataclass
class ProjectRow:
    """Ein Projekt mit seinem Bestand je Kategorie (für die Übersicht über alle Projekte)."""

    project: str
    by_category: dict[str, int] = field(default_factory=dict)
    capped: bool = False

    @property
    def open(self) -> int:
        return sum(n for category, n in self.by_category.items() if category in OPEN_CATEGORIES)

    @property
    def total(self) -> int:
        return sum(self.by_category.values())


def matrix(counts: list[StateCount]) -> tuple[list[ProjectRow], list[tuple[str, str]]]:
    """Projekte mit Bestand je Kategorie und die vorkommenden Kategorien (Schlüssel, Titel)."""
    found: dict[str, ProjectRow] = {}
    categories: set[str] = set()
    for count in counts:
        row = found.setdefault(count.project, ProjectRow(count.project))
        row.by_category[count.category] = row.by_category.get(count.category, 0) + count.count
        row.capped = row.capped or count.capped
        categories.add(count.category)
    ordered = sorted(categories, key=category_order)
    rows = sorted(found.values(), key=lambda r: (-r.open, r.project.casefold()))
    return rows, [(category, category_title(category)) for category in ordered]


@dataclass(frozen=True)
class PeriodState:
    state: str
    category: str
    start: int | None
    end: int | None
    capped: bool

    @property
    def category_title(self) -> str:
        return category_title(self.category)

    @property
    def change(self) -> int | None:
        return None if self.start is None or self.end is None else self.end - self.start


@dataclass(frozen=True)
class PeriodProject:
    project: str
    states: list[PeriodState]
    done: int | None
    """Im Zeitraum abgeschlossen; None, wenn dafür nichts festgehalten ist."""
    done_exact: bool

    def _sum(self, name: str, categories: tuple[str, ...]) -> int | None:
        values = [getattr(s, name) for s in self.states if s.category in categories]
        return None if not values or any(v is None for v in values) else sum(values)

    @property
    def open_start(self) -> int | None:
        return self._sum("start", OPEN_CATEGORIES)

    @property
    def open_end(self) -> int | None:
        return self._sum("end", OPEN_CATEGORIES)

    @property
    def open_change(self) -> int | None:
        start, end = self.open_start, self.open_end
        return None if start is None or end is None else end - start


def period_projects(
    repository: StateRepository, first: date, last: date
) -> tuple[list[PeriodProject], date | None, date | None]:
    """Je Projekt die Zustände zu Beginn und am Ende des Zeitraums (erster und letzter Tag mit
    einem Stand) und die Zahl der abgeschlossenen Tickets; dazu diese beiden Tage."""
    start_day, end_day = repository.first_day(first, last), repository.last_day(last, first)
    starts = {(c.project, c.state): c for c in repository.on(start_day)}
    ends = {(c.project, c.state): c for c in repository.on(end_day)}
    done = repository.done(first, last)
    projects: dict[str, list[PeriodState]] = {}
    for project, state in sorted(set(starts) | set(ends)):
        begin, finish = starts.get((project, state)), ends.get((project, state))
        known = finish or begin
        assert known is not None  # noqa: S101 - der Schlüssel stammt aus einer der beiden Mengen
        projects.setdefault(project, []).append(
            PeriodState(
                state,
                known.category,
                begin.count if begin else None,
                finish.count if finish else None,
                bool((begin and begin.capped) or (finish and finish.capped)),
            )
        )
    found = []
    for project, states in projects.items():
        states.sort(key=lambda s: (category_order(s.category), s.state.casefold()))
        count, exact = done.get(project, (None, True))
        found.append(PeriodProject(project, states, count, exact))
    found.sort(key=lambda p: (-(p.open_end or 0), p.project.casefold()))
    return found, start_day, end_day


CLOSED_CATEGORIES = (COMPLETED, REMOVED)
