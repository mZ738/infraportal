"""Tickets je Status und Projekt (seit 3.28.0).

Verlauf und Berichte der Tickets je Projekt, Anzahl je Status, die
verfügbaren Status je Projekt aus Azure DevOps gelesen. Gezählt werden
dieselben Typen wie in der Übersicht; je Status der Bestand, dazu je Tag, wie viele Tickets in
einen abgeschlossenen Status gewechselt sind.

Gespeichert werden nur Zahlen je Tag, Projekt und Status.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta, tzinfo
from typing import Protocol

from ..db import Database
from ..integrations.azuredevops.client import AzureDevOpsError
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
KEEP_DAYS = 400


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


def count_done(
    client: StateClient,
    project: str,
    states: dict[str, str],
    settings: BoardSettings,
    date_field: str,
    today: date,
    zone: tzinfo,
) -> dict[date, int]:
    """Je Tag der letzten Tage: Tickets in einem abgeschlossenen Zustand, deren Zustand an diesem
    Tag zuletzt wechselte. Tage ohne Abschluss stehen mit 0 da, damit ein früherer Zähler nicht
    stehen bleibt."""
    done = [state for state, category in states.items() if category == COMPLETED]
    days = {today - timedelta(days=back): 0 for back in range(DONE_DAYS + 1)}
    if not done:
        return days
    names = ", ".join(wiql_string(state) for state in done)
    ids = client.query_ids(
        _wiql(
            project,
            f"[{FIELD_STATE}] IN ({names}) AND [{date_field}] >= @Today - {DONE_DAYS}",
            _types_clause(settings),
        ),
        QUERY_LIMIT,
    )
    for item in client.work_item_fields(ids, [FIELD_ID, date_field]) if ids else []:
        fields = item.get("fields")
        value = fields.get(date_field) if isinstance(fields, dict) else None
        if not isinstance(value, str):
            continue
        try:
            moment = datetime.fromisoformat(value)
        except ValueError:
            continue
        if moment.tzinfo is None:
            continue
        day = moment.astimezone(zone).date()
        if day in days:
            days[day] += 1
    return days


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


def collect(
    client: StateClient,
    repository: StateRepository,
    projects: list[str],
    settings: BoardSettings,
    known_fields: set[str],
    today: date,
    zone: tzinfo,
    note: Callable[[str], None],
) -> int:
    """Zählt je Projekt und hält den Tag fest; liefert die Zahl der gezählten Projekte. Scheitert
    ein Projekt, bleibt sein alter Stand, und ``note`` bekommt den Grund."""
    exact = STATE_CHANGE_FIELD in known_fields
    date_field = STATE_CHANGE_FIELD if exact else CHANGED_FIELD
    counts: list[StateCount] = []
    counted: list[str] = []
    for project in projects:
        try:
            states = project_states(client, project, settings)
            found = count_states(client, project, states, settings)
            done = count_done(client, project, states, settings, date_field, today, zone)
        except AzureDevOpsError as exc:
            note(f"Status von {project} nicht lesbar ({exc})")
            continue
        counts.extend(found)
        counted.append(project)
        repository.record_done(project, done, exact)
    repository.record(today, counts, counted)
    return len(counted)
