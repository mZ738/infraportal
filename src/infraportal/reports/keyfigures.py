"""Die Kernzahlen eines Berichts als kurze Liste, für die Nachricht eines Abonnements.

Gerechnet wird mit denselben Funktionen wie auf der Seite; hier wird nur ausgewählt. Die
Management-Summary hat ihre eigene Form (``summary.py``).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from ..db import Database
from ..ticketboard.state_view import period_projects
from ..ticketboard.states import StateRepository
from . import overview, vuln
from .kinds import KINDS, OVERVIEW, TICKETS, VULN, Kind
from .overview import MINUS, Figure
from .period import Period

Allowed = dict[str, tuple[str, str]]


@dataclass(frozen=True)
class Block:
    title: str
    figures: tuple[Figure, ...]


@dataclass(frozen=True)
class KeyFigures:
    kind: Kind
    period: Period
    team: str
    blocks: tuple[Block, ...]
    notes: tuple[str, ...] = ()


def _signed(value: int) -> str:
    return f"+{value}" if value > 0 else f"{MINUS}{-value}" if value < 0 else "unverändert"


def _overview(
    database: Database, period: Period, allowed: Allowed, team: str
) -> tuple[list[Block], list[str]]:
    report = overview.build(database, period, allowed, team)
    blocks = [
        Block(item.title, (Figure(item.sub, item.value, item.sentence), *item.figures))
        for item in report.highlights
    ]
    blocks += [Block(s.title, tuple(s.figures)) for s in report.sections if s.figures]
    return blocks, [*report.notes, *(f"{s.title}: {s.note}" for s in report.sections if s.note)]


def _vulnerabilities(
    database: Database, period: Period, _allowed: Allowed, team: str
) -> tuple[list[Block], list[str]]:
    report = vuln.build(database, period, team)
    if not report.days and not report.history_hidden:
        return [], ["Für diesen Zeitraum gibt es keinen Stand der Schwachstellen."]
    figures = []
    for row in (*report.rows, report.total):
        if report.history_hidden:
            note = f"{row.found} erstmals gesehen, {row.fixed} behoben"
        else:
            note = f"{_signed(row.change or 0)}, {row.new} neu, {row.closed} geschlossen"
        # Ohne Verlauf zählen die Funde selbst, die am Ende offen waren.
        figures.append(Figure(row.title, str(row.aged if row.end is None else row.end), note))
    notes = [report.note] if report.history_hidden else []
    return [Block(f"Offene Funde {period.end_noun}", tuple(figures))], notes


def _tickets(
    database: Database, period: Period, _allowed: Allowed, _team: str
) -> tuple[list[Block], list[str]]:
    projects, _, _ = period_projects(StateRepository(database), period.first, period.last)

    def text(value: int | None) -> str:
        return "unbekannt" if value is None else str(value)

    blocks = [
        Block(
            project.project,
            (
                Figure(
                    f"Offen {period.end_noun}",
                    text(project.open_end),
                    "" if project.open_change is None else _signed(project.open_change),
                ),
                Figure("Abgeschlossen", text(project.done), period.noun),
            ),
        )
        for project in projects
    ]
    return blocks, [] if blocks else ["Für diesen Zeitraum gibt es keinen Stand der Tickets."]


_BUILDERS: dict[str, Callable[[Database, Period, Allowed, str], tuple[list[Block], list[str]]]] = {
    OVERVIEW: _overview,
    VULN: _vulnerabilities,
    TICKETS: _tickets,
}


def build(
    database: Database, key: str, period: Period, allowed: Allowed, team: str = ""
) -> KeyFigures:
    """``key``: eine Art aus ``kinds.py`` außer der Management-Summary. Ob der Benutzer die
    Anwendung des Berichts öffnen darf, prüft der Aufrufer."""
    kind = KINDS[key]
    team = " ".join(team.split()) if kind.by_team else ""
    blocks, notes = _BUILDERS[key](database, period, allowed, team)
    return KeyFigures(kind, period, team, tuple(blocks), tuple(notes))
