"""Tickets je Status und Projekt (seit 3.28.0).

Verlauf und Berichte der Tickets je Projekt, Anzahl je Status, die
verfügbaren Status je Projekt aus Azure DevOps gelesen. Gezählt werden
dieselben Typen wie in der Übersicht; je Status der Bestand, dazu je Tag, wie viele Tickets in
einen abgeschlossenen Status gewechselt sind.

Gespeichert werden nur Zahlen je Tag, Projekt und Status.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, tzinfo
from typing import Protocol

from ..db import Database
from .config import BoardSettings
from .tickets import FIELD_ID, FIELD_PROJECT, FIELD_STATE, FIELD_TYPE, wiql_string

PROPOSED, IN_PROGRESS, RESOLVED, COMPLETED, REMOVED = (
    "Proposed",
    "InProgress",
    "Resolved",
    "Completed",
    "Removed",
)
CATEGORY_TITLES = {
    PROPOSED: "vorgeschlagen",
    IN_PROGRESS: "in Arbeit",
    RESOLVED: "gelöst",
    COMPLETED: "abgeschlossen",
    REMOVED: "entfernt",
}
"""Kategorien der Zustände in Azure DevOps (Work Item Type States - List, ``category``)."""
OTHER = ""
OPEN_CATEGORIES = (PROPOSED, IN_PROGRESS, RESOLVED, OTHER)
QUERY_LIMIT = 20000
"""Mehr liefert eine Abfrage von Azure DevOps nicht; ein Zähler an dieser Grenze heißt
„so viele oder mehr“."""
DONE_DAYS = 7
"""So viele Tage zurück zählt jeder Abruf die abgeschlossenen Tickets neu; fällt das Portal
kürzer aus, entsteht keine Lücke."""
STATE_CHANGE_FIELD = "Microsoft.VSTS.Common.StateChangeDate"
CHANGED_FIELD = "System.ChangedDate"
CREATED_FIELD = "System.CreatedDate"
KEEP_DAYS = 400
AGE_LIMITS = (30, 90, 180, 365)
AGE_TITLES = (
    "bis 30 Tage",
    "31 bis 90 Tage",
    "91 bis 180 Tage",
    "181 bis 365 Tage",
    "über 365 Tage",
)
"""Altersstufen der offenen Tickets, gezählt ab der Anlage."""


def category_order(category: str) -> int:
    order = (PROPOSED, IN_PROGRESS, RESOLVED, COMPLETED, REMOVED)
    return order.index(category) if category in order else len(order)


def category_title(category: str) -> str:
    return CATEGORY_TITLES.get(category, "ohne Kategorie")


class StateClient(Protocol):
    def work_item_types(self, project: str) -> list[str]: ...

    def type_states(self, project: str, work_item_type: str) -> list[tuple[str, str]]: ...

    def query_ids(self, wiql: str, top: int | None = None) -> list[int]: ...

    def work_item_fields(self, ids: list[int], fields: list[str]) -> list[dict[str, object]]: ...


@dataclass(frozen=True)
class StateCount:
    project: str
    state: str
    category: str
    count: int
    capped: bool = False
    """Der Zähler steht an der Grenze der Abfrage: so viele oder mehr."""

    @property
    def text(self) -> str:
        return f"{self.count} oder mehr" if self.capped else str(self.count)


def _types_clause(settings: BoardSettings) -> str:
    if not settings.excluded_types:
        return ""
    names = ", ".join(wiql_string(name) for name in settings.excluded_types)
    return f" AND [{FIELD_TYPE}] NOT IN ({names})"


_SELECT = "SELECT [System.Id] FROM WorkItems WHERE "


def _wiql(project: str, condition: str, types: str) -> str:
    """Abfrage, die nur Nummern liefert. Namen stehen als WIQL-Literale da (wiql_string), die
    Feldnamen sind feste Referenznamen."""
    return _SELECT + f"[{FIELD_PROJECT}] = {wiql_string(project)} AND {condition}{types}"


def project_states(client: StateClient, project: str, settings: BoardSettings) -> dict[str, str]:
    """Zustände des Projekts mit ihrer Kategorie, über alle gezählten Typen. Heißt ein Zustand
    in zwei Typen gleich, gilt die Kategorie des ersten."""
    excluded = {name.casefold() for name in settings.excluded_types}
    found: dict[str, str] = {}
    for kind in client.work_item_types(project):
        if kind.casefold() in excluded:
            continue
        for name, category in client.type_states(project, kind):
            found.setdefault(name, category)
    return found


def count_states(
    client: StateClient, project: str, states: dict[str, str], settings: BoardSettings
) -> list[StateCount]:
    """Je Zustand eine Abfrage, die nur die Nummern zählt."""
    types = _types_clause(settings)
    counts: list[StateCount] = []
    for state, category in states.items():
        ids = client.query_ids(
            _wiql(project, f"[{FIELD_STATE}] = {wiql_string(state)}", types), QUERY_LIMIT
        )
        counts.append(StateCount(project, state, category, len(ids), len(ids) >= QUERY_LIMIT))
    counts.sort(key=lambda c: (category_order(c.category), c.state.casefold()))
    return counts


@dataclass(frozen=True)
class ClosedTicket:
    """Ein Ticket in einem abgeschlossenen Zustand; ohne Titel und ohne Person."""

    id: int
    closed_on: date
    lead_days: float | None
    """Von der Anlage bis zum Abschluss; None ohne brauchbares Anlagedatum."""


def _moment(fields: object, name: str) -> datetime | None:
    value = fields.get(name) if isinstance(fields, dict) else None
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    return moment if moment.tzinfo is not None else None


def closed_tickets(
    client: StateClient,
    project: str,
    states: dict[str, str],
    settings: BoardSettings,
    date_field: str,
    zone: tzinfo,
    *,
    back: int = DONE_DAYS,
    until: int | None = None,
) -> list[ClosedTicket]:
    """Tickets in einem abgeschlossenen Zustand, deren Zustand in den letzten ``back`` Tagen
    zuletzt wechselte; mit ``until`` nur vor dem Tag, der so viele Tage zurückliegt."""
    done = [state for state, category in states.items() if category == COMPLETED]
    if not done:
        return []
    names = ", ".join(wiql_string(state) for state in done)
    condition = f"[{FIELD_STATE}] IN ({names}) AND [{date_field}] >= @Today - {back}"
    if until is not None:
        condition += f" AND [{date_field}] < @Today - {until}"
    ids = client.query_ids(_wiql(project, condition, _types_clause(settings)), QUERY_LIMIT)
    found: list[ClosedTicket] = []
    fields = [FIELD_ID, CREATED_FIELD, date_field]
    for item in client.work_item_fields(ids, fields) if ids else []:
        number, closed = item.get("id"), _moment(item.get("fields"), date_field)
        if not isinstance(number, int) or closed is None:
            continue
        created = _moment(item.get("fields"), CREATED_FIELD)
        days = (closed - created).total_seconds() / 86400 if created is not None else -1.0
        found.append(
            ClosedTicket(number, closed.astimezone(zone).date(), days if days >= 0 else None)
        )
    return found


def done_per_day(closed: list[ClosedTicket], today: date, back: int = DONE_DAYS) -> dict[date, int]:
    """Abgeschlossen je Tag. Tage ohne Abschluss stehen mit 0 da, damit ein früherer Zähler nicht
    stehen bleibt."""
    days = {today - timedelta(days=n): 0 for n in range(back + 1)}
    for ticket in closed:
        if ticket.closed_on in days:
            days[ticket.closed_on] += 1
    return days


def open_ages(
    client: StateClient, project: str, states: dict[str, str], settings: BoardSettings
) -> list[tuple[int, bool]]:
    """Offene Tickets je Altersstufe (``AGE_TITLES``) seit der Anlage, dazu ob der Zähler an der
    Grenze der Abfrage steht. Je Stufe eine Abfrage, die nur die Nummern zählt."""
    names = ", ".join(
        wiql_string(s) for s, category in states.items() if category in OPEN_CATEGORIES
    )
    if not names:
        return [(0, False)] * len(AGE_TITLES)
    counts: list[tuple[int, bool]] = []
    for younger, older in zip((None, *AGE_LIMITS), (*AGE_LIMITS, None), strict=True):
        condition = f"[{FIELD_STATE}] IN ({names})"
        if older is not None:
            condition += f" AND [{CREATED_FIELD}] >= @Today - {older}"
        if younger is not None:
            condition += f" AND [{CREATED_FIELD}] < @Today - {younger}"
        ids = client.query_ids(_wiql(project, condition, _types_clause(settings)), QUERY_LIMIT)
        counts.append((len(ids), len(ids) >= QUERY_LIMIT))
    return counts


class StateRepository:
    def __init__(self, database: Database) -> None:
        self._db = database

    def record(self, day: date, counts: list[StateCount], projects: list[str]) -> None:
        """Bestand des Tages für die genannten Projekte; ein zweiter Lauf überschreibt. Ein
        Projekt, dessen Abruf scheiterte, steht nicht in ``projects`` und behält seinen Stand."""
        oldest = (day - timedelta(days=KEEP_DAYS)).isoformat()
        with self._db.transaction() as conn:
            conn.execute("DELETE FROM board_state_counts WHERE day < ?", (oldest,))
            conn.execute("DELETE FROM board_done WHERE day < ?", (oldest,))
            for project in projects:
                conn.execute(
                    "DELETE FROM board_state_counts WHERE day = ? AND project = ?",
                    (day.isoformat(), project),
                )
            conn.executemany(
                "INSERT INTO board_state_counts (day, project, state, category, count, capped)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                [
                    (day.isoformat(), c.project, c.state, c.category, c.count, int(c.capped))
                    for c in counts
                ],
            )

    def record_done(self, project: str, days: dict[date, int], exact: bool) -> None:
        with self._db.transaction() as conn:
            conn.executemany(
                "INSERT OR REPLACE INTO board_done (day, project, count, exact)"
                " VALUES (?, ?, ?, ?)",
                [(day.isoformat(), project, count, int(exact)) for day, count in days.items()],
            )

    def last_day(self, until: date | None = None, since: date | None = None) -> date | None:
        query, params = "SELECT MAX(day) FROM board_state_counts WHERE 1 = 1", []
        if until is not None:
            query += " AND day <= ?"
            params.append(until.isoformat())
        if since is not None:
            query += " AND day >= ?"
            params.append(since.isoformat())
        with self._db.connect() as conn:
            row = conn.execute(query, params).fetchone()
        return date.fromisoformat(row[0]) if row and row[0] else None

    def first_day(self, since: date, until: date) -> date | None:
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT MIN(day) FROM board_state_counts WHERE day BETWEEN ? AND ?",
                (since.isoformat(), until.isoformat()),
            ).fetchone()
        return date.fromisoformat(row[0]) if row and row[0] else None

    def on(self, day: date | None, project: str = "") -> list[StateCount]:
        if day is None:
            return []
        query = (
            "SELECT project, state, category, count, capped FROM board_state_counts WHERE day = ?"
        )
        params: list[object] = [day.isoformat()]
        if project:
            query += " AND project = ?"
            params.append(project)
        with self._db.connect() as conn:
            rows = conn.execute(query, params).fetchall()
        found = [
            StateCount(r["project"], r["state"], r["category"], r["count"], bool(r["capped"]))
            for r in rows
        ]
        found.sort(
            key=lambda c: (c.project.casefold(), category_order(c.category), c.state.casefold())
        )
        return found

    def series(self, project: str, since: date, until: date) -> dict[str, list[tuple[date, int]]]:
        """Je Zustand des Projekts die Werte im Zeitraum, ältester zuerst."""
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT day, state, count FROM board_state_counts"
                " WHERE project = ? AND day BETWEEN ? AND ? ORDER BY day",
                (project, since.isoformat(), until.isoformat()),
            ).fetchall()
        found: dict[str, list[tuple[date, int]]] = {}
        for row in rows:
            found.setdefault(row["state"], []).append(
                (date.fromisoformat(row["day"]), row["count"])
            )
        return found

    def done(self, since: date, until: date) -> dict[str, tuple[int, bool]]:
        """Je Projekt (abgeschlossen im Zeitraum, genau gezählt?)."""
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT project, SUM(count) AS n, MIN(exact) AS exact FROM board_done"
                " WHERE day BETWEEN ? AND ? GROUP BY project",
                (since.isoformat(), until.isoformat()),
            ).fetchall()
        return {row["project"]: (row["n"] or 0, bool(row["exact"])) for row in rows}
