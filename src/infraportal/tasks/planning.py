"""Aufgaben: Zeitstrahl, Jahreskalender und Auslastung (seit 3.51.0).

Alle drei Ansichten zeigen zwölf Monate ab dem Ersten des laufenden Monats. Hier steht nur die
Rechnung; die Seiten baut ``web/planning.py``.

- **Zeitstrahl:** je Aufgabe eine Zeile, gruppiert nach verantwortlicher Person. Ein Balken reicht
  vom Beginn bis zur Fälligkeit. Beginn ist das Feld „Beginn“ der Aufgabe, sonst der Tag, an dem
  sie zum ersten Mal nicht mehr „Offen“ war. Ohne Beginn steht ein Punkt an der Fälligkeit. Eine
  Aufgabe, deren Fälligkeit vor dem Fenster liegt, bleibt am linken Rand stehen, solange sie
  nicht erledigt ist.
- **Jahreskalender:** je Tag die Zahl der fälligen Aufgaben, getrennt nach offen, überfällig und
  erledigt, dazu die künftigen Termine wiederkehrender Aufgaben.
- **Auslastung:** je Person und Monat die Zahl der nicht erledigten Aufgaben mit Fälligkeit in
  diesem Monat. Gemessen wird die Anzahl, kein Aufwand.
"""

from __future__ import annotations

import calendar
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta

from .models import STATUS_WAITING, Task
from .recurrence import next_due

MONTHS = 12
MONTH_TITLES = (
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
MONTH_SHORT = ("Jan", "Feb", "Mär", "Apr", "Mai", "Jun", "Jul", "Aug", "Sep", "Okt", "Nov", "Dez")
WEEKDAYS = ("Mo", "Di", "Mi", "Do", "Fr", "Sa", "So")
SOON_DAYS = 14
MAX_PLANNED = 400
"""Obergrenze für vorausberechnete Termine einer wiederkehrenden Aufgabe (täglich: ein Jahr)."""

TONE_LATE = "late"
TONE_WAIT = "wait"
TONE_NORMAL = "normal"
TONE_DONE = "done"

KIND_BAR = "bar"
KIND_DOT = "dot"
KIND_OPEN = "open"
"""Beginn ohne Fälligkeit: Balken vom Beginn bis heute, nach rechts offen."""


def month_start(day: date) -> date:
    return day.replace(day=1)


def add_months(first: date, months: int) -> date:
    index = first.year * 12 + (first.month - 1) + months
    return date(index // 12, index % 12 + 1, 1)


@dataclass(frozen=True)
class Window:
    """Zwölf Monate ab dem Ersten des laufenden Monats; ``end`` gehört nicht mehr dazu."""

    start: date
    end: date
    today: date

    @property
    def months(self) -> list[date]:
        return [add_months(self.start, index) for index in range(MONTHS)]

    def contains(self, day: date) -> bool:
        return self.start <= day < self.end

    def position(self, day: date) -> float:
        """Lage eines Tages in Prozent der Breite; jeder Monat ist gleich breit."""
        if day <= self.start:
            return 0.0
        if day >= self.end:
            return 100.0
        index = (day.year - self.start.year) * 12 + (day.month - self.start.month)
        days = calendar.monthrange(day.year, day.month)[1]
        return round((index + (day.day - 1) / days) / MONTHS * 100, 2)

    def month_index(self, day: date) -> int | None:
        if not self.contains(day):
            return None
        return (day.year - self.start.year) * 12 + (day.month - self.start.month)


def window(today: date) -> Window:
    start = month_start(today)
    return Window(start, add_months(start, MONTHS), today)


def month_label(first: date, *, short: bool = False) -> str:
    if short:
        return f"{MONTH_SHORT[first.month - 1]} {first.year % 100:02d}"
    return f"{MONTH_TITLES[first.month - 1]} {first.year}"


def tone_of(task: Task, today: date) -> str:
    """Rot schlägt gelb: Eine überfällige Aufgabe ist rot, auch wenn sie wartet. Gelb heißt seit
    3.65.0 auch blockiert; der Text sagt, welches von beiden."""
    if task.is_done:
        return TONE_DONE
    if task.overdue(today):
        return TONE_LATE
    if task.status == STATUS_WAITING or task.blocked:
        return TONE_WAIT
    return TONE_NORMAL


# --- Zeitstrahl -----------------------------------------------------------------------------


@dataclass(frozen=True)
class Bar:
    task: Task
    kind: str
    tone: str
    left: float
    width: float
    begin: date | None
    before: bool = False
    """Die Fälligkeit liegt vor dem Fenster; die Aufgabe steht am linken Rand."""
    after: bool = False
    """Die Fälligkeit liegt hinter dem Fenster; der Balken läuft rechts hinaus."""


def bar_of(task: Task, win: Window) -> Bar | None:
    """Balken oder Punkt einer nicht erledigten Aufgabe; None, wenn sie kein Datum im Fenster
    hat (ohne Beginn und ohne Fälligkeit, oder alles erst nach dem Fenster)."""
    begin, due = task.begin, task.due_on
    tone = tone_of(task, win.today)
    if due is None:
        if begin is None or begin >= win.end:
            return None
        left = win.position(begin)
        right = win.position(max(win.today + timedelta(days=1), begin + timedelta(days=1)))
        return Bar(task, KIND_OPEN, tone, left, max(right - left, 0.0), begin)
    if due < win.start:
        return Bar(task, KIND_DOT, tone, 0.0, 0.0, begin, before=True)
    if begin is None or begin > due:
        if due >= win.end:
            return None
        return Bar(task, KIND_DOT, tone, win.position(due), 0.0, begin)
    if begin >= win.end:
        return None
    left = win.position(begin)
    right = win.position(due + timedelta(days=1))
    return Bar(task, KIND_BAR, tone, left, max(right - left, 0.0), begin, after=due >= win.end)


@dataclass(frozen=True)
class Lane:
    """Zeile einer Person im Zeitstrahl."""

    person_id: int | None
    label: str
    bars: list[Bar]


@dataclass(frozen=True)
class Timeline:
    lanes: list[Lane]
    undated: list[Task]
    """Nicht erledigt, aber ohne Beginn und ohne Fälligkeit."""
    later: list[Task]
    """Alles erst nach dem Fenster."""
    today_position: float


def timeline(tasks: Sequence[Task], win: Window, labels: dict[int, str]) -> Timeline:
    lanes: dict[int | None, list[Bar]] = {}
    undated: list[Task] = []
    later: list[Task] = []
    for task in tasks:
        if task.is_done:
            continue
        bar = bar_of(task, win)
        if bar is None:
            (undated if task.due_on is None and task.begin is None else later).append(task)
            continue
        lanes.setdefault(task.assignee_id, []).append(bar)

    def name(person_id: int | None) -> str:
        if person_id is None:
            return "Ohne Verantwortlichen"
        return labels.get(person_id, f"Benutzer {person_id}")

    ordered = sorted(lanes, key=lambda pid: (pid is not None, name(pid).casefold()))
    return Timeline(
        [
            Lane(
                pid,
                name(pid),
                sorted(
                    lanes[pid],
                    key=lambda b: (not b.before, b.left, b.task.title.casefold(), b.task.id),
                ),
            )
            for pid in ordered
        ],
        undated,
        later,
        win.position(win.today),
    )


# --- Jahreskalender -------------------------------------------------------------------------


@dataclass
class Day:
    day: date
    open: int = 0
    late: int = 0
    done: int = 0
    planned: int = 0
    """Künftige Termine wiederkehrender Aufgaben (die Folgeaufgabe gibt es noch nicht)."""

    @property
    def total(self) -> int:
        return self.open + self.late + self.done + self.planned


@dataclass(frozen=True)
class Month:
    first: date
    weeks: list[list[Day | None]]
    due: int
    """Fällige, nicht erledigte Aufgaben im Monat (offen und überfällig)."""

    @property
    def title(self) -> str:
        return month_label(self.first)

    @property
    def key(self) -> str:
        return self.first.strftime("%Y-%m")


@dataclass(frozen=True)
class Planned:
    """Vorausberechneter Termin einer wiederkehrenden Aufgabe."""

    task: Task
    day: date


@dataclass(frozen=True)
class Year:
    months: list[Month]
    before: list[Task]
    """Überfällig mit Fälligkeit vor dem Fenster; bleiben sichtbar, bis sie erledigt sind."""
    undated: list[Task]
    planned: list[Planned] = field(default_factory=list)


def planned_dates(task: Task, win: Window) -> list[date]:
    """Termine, an denen die Aufgabe nach ihrer jetzigen Fälligkeit wieder fällig würde. Der
    Takt hängt an der Fälligkeit; wird sie verspätet erledigt, verschiebt sich nichts."""
    if not task.recurs or task.due_on is None:
        return []
    found: list[date] = []
    current = task.due_on
    while len(found) < MAX_PLANNED:
        current = next_due(current, task.recurrence, current, task.recurrence_day)
        if current >= win.end:
            break
        if current >= win.start and current > win.today:
            found.append(current)
    return found


def year(tasks: Sequence[Task], win: Window) -> Year:
    days: dict[date, Day] = {}
    before: list[Task] = []
    undated: list[Task] = []
    planned: list[Planned] = []

    def cell(day: date) -> Day:
        return days.setdefault(day, Day(day))

    for task in tasks:
        if task.due_on is None:
            if not task.is_done:
                undated.append(task)
            continue
        if not task.is_done:
            for day in planned_dates(task, win):
                cell(day).planned += 1
                planned.append(Planned(task, day))
        if not win.contains(task.due_on):
            if task.due_on < win.start and not task.is_done:
                before.append(task)
            continue
        entry = cell(task.due_on)
        if task.is_done:
            entry.done += 1
        elif task.overdue(win.today):
            entry.late += 1
        else:
            entry.open += 1
    months: list[Month] = []
    for first in win.months:
        weeks: list[list[Day | None]] = []
        for week in calendar.Calendar(firstweekday=0).monthdatescalendar(first.year, first.month):
            weeks.append([cell(day) if day.month == first.month else None for day in week])
        due = sum(
            entry.open + entry.late
            for entry in days.values()
            if entry.day.year == first.year and entry.day.month == first.month
        )
        months.append(Month(first, weeks, due))
    return Year(months, before, undated, sorted(planned, key=lambda p: (p.day, p.task.id)))


def chosen_tasks(
    tasks: Sequence[Task], found: Year, *, day: date | None = None, month: date | None = None
) -> tuple[list[Task], list[Planned]]:
    """Aufgaben und vorausberechnete Termine eines Tages oder eines Monats."""

    def hit(value: date | None) -> bool:
        if value is None:
            return False
        if day is not None:
            return value == day
        return month is not None and (value.year, value.month) == (month.year, month.month)

    return (
        [task for task in tasks if hit(task.due_on)],
        [entry for entry in found.planned if hit(entry.day)],
    )


# --- Auslastung -----------------------------------------------------------------------------


@dataclass
class Cell:
    own: int = 0
    helping: int = 0

    @property
    def level(self) -> int:
        """Stufe der Einfärbung nach der Zahl der eigenen Aufgaben."""
        if self.own == 0:
            return 0
        return min(5, (self.own + 1) // 2)


@dataclass
class LoadRow:
    person_id: int | None
    label: str
    months: list[Cell]
    before: Cell = field(default_factory=Cell)
    """Fälligkeit vor dem Fenster, also seit mindestens einem Monat überfällig."""
    undated: Cell = field(default_factory=Cell)
    later: Cell = field(default_factory=Cell)
    open: int = 0
    overdue: int = 0
    soon: int = 0
    """Fällig in den nächsten 14 Tagen (heute eingeschlossen)."""
    waiting: int = 0
    helping: int = 0

    @property
    def total(self) -> int:
        return self.open


def load(tasks: Sequence[Task], win: Window, people: Sequence[tuple[int, str]]) -> list[LoadRow]:
    """Je Person die nicht erledigten Aufgaben nach Monat der Fälligkeit. ``people`` sind die
    Personen des Sachgebiets (Nummer, Name); wer sonst noch Aufgaben hat, kommt dazu."""
    rows: dict[int | None, LoadRow] = {}
    names = dict(people)

    def row(person_id: int | None) -> LoadRow:
        if person_id not in rows:
            label = (
                "Ohne Verantwortlichen"
                if person_id is None
                else names.get(person_id, f"Benutzer {person_id}")
            )
            rows[person_id] = LoadRow(person_id, label, [Cell() for _ in range(MONTHS)])
        return rows[person_id]

    for person_id, _ in people:
        row(person_id)
    soon_until = win.today + timedelta(days=SOON_DAYS)

    def place(entry: LoadRow, task: Task) -> Cell:
        if task.due_on is None:
            return entry.undated
        if task.due_on < win.start:
            return entry.before
        index = win.month_index(task.due_on)
        return entry.later if index is None else entry.months[index]

    for task in tasks:
        if task.is_done:
            continue
        entry = row(task.assignee_id)
        place(entry, task).own += 1
        entry.open += 1
        if task.overdue(win.today):
            entry.overdue += 1
        if task.due_on is not None and win.today <= task.due_on <= soon_until:
            entry.soon += 1
        if task.status == STATUS_WAITING:
            entry.waiting += 1
        for helper in task.contributor_ids:
            other = row(helper)
            place(other, task).helping += 1
            other.helping += 1
    return sorted(
        rows.values(), key=lambda r: (r.person_id is None, r.label.casefold(), r.person_id or 0)
    )


__all__ = [
    "KIND_BAR",
    "KIND_DOT",
    "KIND_OPEN",
    "MONTHS",
    "SOON_DAYS",
    "TONE_DONE",
    "TONE_LATE",
    "TONE_NORMAL",
    "TONE_WAIT",
    "WEEKDAYS",
    "Bar",
    "Cell",
    "Day",
    "Lane",
    "LoadRow",
    "Month",
    "Planned",
    "Timeline",
    "Window",
    "Year",
    "add_months",
    "bar_of",
    "chosen_tasks",
    "load",
    "month_label",
    "planned_dates",
    "timeline",
    "tone_of",
    "window",
    "year",
]
