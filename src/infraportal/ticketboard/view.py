"""Was die Seite der Ticket-Übersicht zeigt: Filter, Kennzahlen, Verlauf (ohne Web-Rahmen)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date

from .people import Person
from .repository import DayCount
from .tickets import Rated

SHOW_ALL = "alle"
SHOW_STALE = "liegengeblieben"
SHOW_DUE = "termin"
SHOW_NO_DUE = "ohne-termin"
SHOW_UNASSIGNED = "nicht-zugewiesen"
SHOW_TITLES = {
    SHOW_ALL: "alle",
    SHOW_STALE: "liegengeblieben",
    SHOW_DUE: "Termin überschritten",
    SHOW_NO_DUE: "ohne Termin",
    SHOW_UNASSIGNED: "nicht zugewiesen",
}
PAGE_SIZE = 100
"""So viele Tickets je Seite (seit 3.23.1, vorher die ersten 500 auf einmal). Der Export enthält
alle."""
TAB_TICKETS = "tickets"
TAB_PROJECTS = "projekte"
TAB_STATES = "status"
TAB_HISTORY = "verlauf"
TAB_LEAD = "durchlaufzeit"
TAB_PEOPLE = "personen"
TAB_TITLES = {
    TAB_TICKETS: "Tickets",
    TAB_PROJECTS: "Projekte",
    TAB_STATES: "Status",
    TAB_HISTORY: "Verlauf",
    TAB_LEAD: "Durchlaufzeit",
    TAB_PEOPLE: "Personen",
}
"""Reiter der Seite (seit 3.32.0, vorher alles untereinander). In der Adresse als ``tab``;
„Tickets“ ist die Vorgabe."""
MAX_TERM = 100
HISTORY_DAYS = 90
NO_PERSON = "(nicht zugewiesen)"


def read_tab(value: object) -> str:
    """Der Reiter aus der Adresse; Unbekanntes ist „Tickets“."""
    text = str(value or "").strip().lower()
    return text if text in TAB_TITLES else TAB_TICKETS


@dataclass(frozen=True)
class Filter:
    project: str = ""
    show: str = SHOW_ALL
    priority: str = ""
    term: str = ""
    """Teil des Titels oder die Nummer."""
    person: str = ""
    """Teil von Name, Konto oder Mailadresse; wirkt nur mit abgerufenen Personen."""
    no_mail: bool = False
    """Seit 4.4.0: nur Personen ohne E-Mail-Adresse; wirkt nur mit abgerufenen Personen."""

    @classmethod
    def read(cls, values: Mapping[str, str]) -> Filter:
        def text(name: str) -> str:
            return " ".join(str(values.get(name) or "").split())[:MAX_TERM]

        show = text("show")
        return cls(
            project=text("project"),
            show=show if show in SHOW_TITLES else SHOW_ALL,
            priority=text("priority"),
            term=text("q"),
            person=text("person"),
            no_mail=text("no_mail") == "1",
        )

    def query(self, **changes: str) -> dict[str, str]:
        """Für Links und versteckte Felder; leere Werte und die Vorgabe fehlen."""
        values = {
            "project": self.project,
            "show": "" if self.show == SHOW_ALL else self.show,
            "priority": self.priority,
            "q": self.term,
            **changes,
        }
        return {name: value for name, value in values.items() if value}

    def describe(self) -> str:
        """Für das Änderungsprotokoll."""
        parts = [
            f"Projekt {self.project}" if self.project else "alle Projekte",
            SHOW_TITLES[self.show] if self.show != SHOW_ALL else "",
            f"Priorität {self.priority}" if self.priority else "",
            f"Suche „{self.term}“" if self.term else "",
            "ohne E-Mail-Adresse" if self.no_mail else "",
        ]
        return ", ".join(part for part in parts if part)

    def accepts(self, rated: Rated) -> bool:
        ticket = rated.ticket
        if self.project and ticket.project != self.project:
            return False
        if self.priority and ticket.priority.casefold() != self.priority.casefold():
            return False
        if self.term:
            wanted = self.term.casefold().removeprefix("#")
            if wanted not in ticket.title.casefold() and wanted != str(ticket.id):
                return False
        return {
            SHOW_ALL: True,
            SHOW_STALE: rated.stale,
            SHOW_DUE: rated.due_passed,
            SHOW_NO_DUE: rated.due_missing,
            SHOW_UNASSIGNED: not ticket.assigned,
        }[self.show]


@dataclass
class Tally:
    """Kennzahlen einer Gruppe von Tickets (Projekt oder Person)."""

    name: str
    total: int = 0
    stale: int = 0
    due_passed: int = 0
    due_missing: int = 0
    unassigned: int = 0
    oldest: int = 0
    """Meiste Tage ohne Änderung."""
    mail: str = ""
    person: bool = False
    """Zeile einer Person; falsch bei „(nicht zugewiesen)“ und bei Projekten."""

    def add(self, rated: Rated) -> None:
        self.total += 1
        self.stale += rated.stale
        self.due_passed += rated.due_passed
        self.due_missing += rated.due_missing
        self.unassigned += not rated.ticket.assigned
        self.oldest = max(self.oldest, rated.days_inactive)


def tally(rows: Iterable[Rated], name: str = "Gesamt") -> Tally:
    found = Tally(name)
    for rated in rows:
        found.add(rated)
    return found


def by_project(rows: Iterable[Rated]) -> list[Tally]:
    found: dict[str, Tally] = {}
    for rated in rows:
        found.setdefault(rated.ticket.project, Tally(rated.ticket.project)).add(rated)
    return sorted(found.values(), key=lambda t: (-t.stale, -t.total, t.name.casefold()))


def by_person(rows: Iterable[Rated], people: Mapping[int, Person]) -> list[Tally]:
    found: dict[str, Tally] = {}
    for rated in rows:
        person = people.get(rated.ticket.id)
        key = person.key if person else ""
        entry = found.get(key)
        if entry is None:
            entry = found[key] = Tally(
                person.name if person else NO_PERSON,
                mail=person.mail if person else "",
                person=person is not None,
            )
        entry.add(rated)
    return sorted(found.values(), key=lambda t: (-t.stale, -t.total, t.name.casefold()))


@dataclass(frozen=True)
class Point:
    day: date
    value: float
    x: float
    y: float


@dataclass(frozen=True)
class History:
    """Werte je Tag oder Monat als Linie; die Koordinaten gelten im Kasten WIDTH mal HEIGHT."""

    points: tuple[Point, ...] = ()
    top: float = 0
    rows: tuple[tuple[date, int, int, int], ...] = field(default=())
    """Tag, liegengeblieben, Termin überschritten, nicht zugewiesen (für die Tabelle)."""

    WIDTH = 640
    HEIGHT = 180
    LEFT, RIGHT, TOP, BOTTOM = 40, 12, 12, 24

    @property
    def path(self) -> str:
        return " ".join(f"{point.x:.1f},{point.y:.1f}" for point in self.points)

    @property
    def drawable(self) -> bool:
        return len(self.points) >= 2


def line(
    values: Mapping[date, float], rows: tuple[tuple[date, int, int, int], ...] = ()
) -> History:
    """Die Werte als Linie, von 0 bis zum höchsten."""
    if not values:
        return History(rows=rows)
    days = sorted(values)
    first, span = days[0], max((days[-1] - days[0]).days, 1)
    top = max(*values.values(), 1)
    width = History.WIDTH - History.LEFT - History.RIGHT
    height = History.HEIGHT - History.TOP - History.BOTTOM
    points = tuple(
        Point(
            day,
            values[day],
            History.LEFT + width * (day - first).days / span,
            History.TOP + height * (1 - values[day] / top),
        )
        for day in days
    )
    return History(points, top, rows)


def history(counts: Iterable[DayCount], project: str) -> History:
    per_day: dict[date, tuple[int, int, int]] = {}
    for count in counts:
        if project and count.project != project:
            continue
        stale, due_passed, unassigned = per_day.get(count.day, (0, 0, 0))
        per_day[count.day] = (
            stale + count.stale,
            due_passed + count.due_passed,
            unassigned + count.unassigned,
        )
    rows = tuple((day, *per_day[day]) for day in sorted(per_day, reverse=True))
    return line({day: numbers[0] for day, numbers in per_day.items()}, rows)
