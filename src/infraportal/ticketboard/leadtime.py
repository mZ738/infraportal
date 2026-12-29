"""Durchlaufzeit der Tickets von der Anlage bis zum Abschluss, je Projekt und Monat.

Gespeichert wird je abgeschlossenem Ticket nur Nummer, Projekt, Tag des Abschlusses und die Dauer
in Tagen: kein Titel und keine Person. Der Abruf liest die jüngsten Abschlüsse ohnehin
(``states.closed_tickets``); ältere holt er in Schritten nach (``collect.py``).
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta

from ..db import Database
from .states import AGE_TITLES, DONE_DAYS, ClosedTicket

MONTHS_BACK = 12
"""So viele volle Monate vor dem laufenden bleiben gespeichert und werden nachgeladen."""


def month_of(day: date) -> date:
    return day.replace(day=1)


def next_month(month: date) -> date:
    return month_of(month + timedelta(days=31))


def first_month(today: date) -> date:
    months = today.year * 12 + today.month - 1 - MONTHS_BACK
    return date(months // 12, months % 12 + 1, 1)


@dataclass(frozen=True)
class Span:
    """Welche Tage eines Projekts lückenlos gelesen sind."""

    oldest: date
    newest: date
    basis: str
    """Wonach gezählt wurde (Datumsfeld, ausgenommene Typen). Ändert sich das, beginnt das
    Projekt von vorn, sonst mischten sich zwei Zählweisen."""
    exact: bool
    """Falsch: Der Abschluss ist nur das Datum der letzten Änderung."""


class LeadRepository:
    def __init__(self, database: Database) -> None:
        self._db = database

    def spans(self) -> dict[str, Span]:
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT project, oldest, newest, basis, exact FROM board_lead_spans"
            ).fetchall()
        return {
            row["project"]: Span(
                date.fromisoformat(row["oldest"]),
                date.fromisoformat(row["newest"]),
                row["basis"],
                bool(row["exact"]),
            )
            for row in rows
        }

    def recent_days(self, project: str, basis: str, today: date) -> int:
        """So viele Tage zurück liest der Abruf: eine Woche, nach einer längeren Pause bis zum
        letzten Stand, höchstens die aufbewahrte Zeit."""
        span = self.spans().get(project)
        gap = (today - span.newest).days if span is not None and span.basis == basis else 0
        return min(max(DONE_DAYS, gap), (today - first_month(today)).days)

    def prune(self, projects: Collection[str], today: date) -> None:
        """Löscht, was zu alt ist, und Projekte, die nicht mehr gezählt werden."""
        gone = [project for project in self.spans() if project not in projects]
        with self._db.transaction() as conn:
            conn.execute(
                "DELETE FROM board_closed WHERE closed_on < ?", (first_month(today).isoformat(),)
            )
            for project in gone:
                for table in ("board_closed", "board_lead_spans", "board_open_ages"):
                    conn.execute(f"DELETE FROM {table} WHERE project = ?", (project,))  # noqa: S608 - feste Namen

    def record(
        self,
        project: str,
        closed: Iterable[ClosedTicket],
        *,
        since: date,
        today: date,
        basis: str,
        exact: bool,
        recent: bool,
    ) -> None:
        """Abschlüsse ab ``since``. ``recent``: bis heute gelesen, ersetzt diese Tage ganz; ein
        wieder geöffnetes Ticket fällt so heraus. Sonst ein nachgeladenes Stück davor."""
        span = self.spans().get(project)
        with self._db.transaction() as conn:
            if span is not None and span.basis != basis:
                conn.execute("DELETE FROM board_closed WHERE project = ?", (project,))
                span = None
            if recent:
                # Ohne den Randtag: Den rechnet Azure DevOps in seiner eigenen Zeitzone.
                conn.execute(
                    "DELETE FROM board_closed WHERE project = ? AND closed_on > ?",
                    (project, since.isoformat()),
                )
            conn.executemany(
                "INSERT OR REPLACE INTO board_closed (id, project, closed_on, lead_days)"
                " VALUES (?, ?, ?, ?)",
                [
                    (ticket.id, project, ticket.closed_on.isoformat(), ticket.lead_days)
                    for ticket in closed
                    if ticket.lead_days is not None
                ],
            )
            conn.execute(
                "INSERT OR REPLACE INTO board_lead_spans (project, oldest, newest, basis, exact)"
                " VALUES (?, ?, ?, ?, ?)",
                (
                    project,
                    min(since, span.oldest if span else since).isoformat(),
                    (today if recent or span is None else span.newest).isoformat(),
                    basis,
                    int(exact),
                ),
            )

    def closed(self, project: str = "") -> list[tuple[str, date, float]]:
        """(Projekt, Monat des Abschlusses, Dauer in Tagen) je Ticket."""
        query = "SELECT project, substr(closed_on, 1, 7) AS month, lead_days FROM board_closed"
        params: tuple[str, ...] = ()
        if project:
            query, params = query + " WHERE project = ?", (project,)
        with self._db.connect() as conn:
            rows = conn.execute(query, params).fetchall()
        months = {row["month"]: date.fromisoformat(row["month"] + "-01") for row in rows}
        return [(row["project"], months[row["month"]], row["lead_days"]) for row in rows]

    def record_ages(self, project: str, counts: Sequence[tuple[int, bool]]) -> None:
        with self._db.transaction() as conn:
            conn.executemany(
                "INSERT OR REPLACE INTO board_open_ages (project, bucket, count, capped)"
                " VALUES (?, ?, ?, ?)",
                [(project, bucket, n, int(capped)) for bucket, (n, capped) in enumerate(counts)],
            )

    def ages(self, project: str = "") -> dict[str, list[str]]:
        """Je Projekt die Zahl der offenen Tickets je Altersstufe, als Text."""
        query = "SELECT project, bucket, count, capped FROM board_open_ages"
        params: tuple[str, ...] = ()
        if project:
            query, params = query + " WHERE project = ?", (project,)
        found: dict[str, list[str]] = {}
        with self._db.connect() as conn:
            for row in conn.execute(query, params):
                cells = found.setdefault(row["project"], ["0"] * len(AGE_TITLES))
                cells[row["bucket"]] = f"{row['count']}{' oder mehr' if row['capped'] else ''}"
        return dict(sorted(found.items(), key=lambda item: item[0].casefold()))
