"""Was die Ticket-Übersicht speichert: den zuletzt gelesenen Stand und Zählerstände je Tag.

Keine Personen: Zu jedem Ticket steht nur, ob es zugewiesen ist. Der Verlauf enthält nur Zahlen je
Tag und Projekt.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

from ..db import Database, from_db_timestamp, to_db_timestamp
from .tickets import Ticket

KEEP_DAYS = 400
"""So lange bleiben die Zählerstände des Verlaufs."""


@dataclass(frozen=True)
class DayCount:
    day: date
    project: str
    stale: int
    due_passed: int
    unassigned: int


def _moment(value: str | None) -> datetime | None:
    return from_db_timestamp(value) if value else None


class BoardRepository:
    def __init__(self, database: Database) -> None:
        self._db = database

    def replace(self, tickets: list[Ticket]) -> None:
        """Der neue Stand ersetzt den alten ganz: Was Azure DevOps nicht mehr liefert, ist
        erledigt, geändert oder nicht mehr sichtbar."""
        rows = [
            (
                t.id,
                t.title,
                t.project,
                t.type,
                t.state,
                t.priority,
                to_db_timestamp(t.created) if t.created else None,
                to_db_timestamp(t.changed),
                t.due.isoformat() if t.due else None,
                int(t.assigned),
            )
            for t in tickets
        ]
        with self._db.transaction() as conn:
            conn.execute("DELETE FROM board_tickets")
            conn.executemany(
                "INSERT OR REPLACE INTO board_tickets (id, title, project, type, state, priority,"
                " created_at, changed_at, due_date, assigned)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                rows,
            )

    def tickets(self) -> list[Ticket]:
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT id, title, project, type, state, priority, created_at, changed_at,"
                " due_date, assigned FROM board_tickets ORDER BY changed_at, id"
            ).fetchall()
        found: list[Ticket] = []
        for row in rows:
            changed = _moment(row["changed_at"])
            if changed is None:
                continue
            found.append(
                Ticket(
                    id=row["id"],
                    title=row["title"],
                    project=row["project"],
                    type=row["type"],
                    state=row["state"],
                    priority=row["priority"],
                    created=_moment(row["created_at"]),
                    changed=changed,
                    due=date.fromisoformat(row["due_date"]) if row["due_date"] else None,
                    assigned=bool(row["assigned"]),
                )
            )
        return found

    def record_counts(self, day: date, counts: list[DayCount]) -> None:
        """Zählerstand des Tages; ein zweiter Lauf am selben Tag überschreibt den ersten."""
        oldest = date.fromordinal(day.toordinal() - KEEP_DAYS).isoformat()
        with self._db.transaction() as conn:
            conn.execute(
                "DELETE FROM board_counts WHERE day = ? OR day < ?", (day.isoformat(), oldest)
            )
            conn.executemany(
                "INSERT INTO board_counts (day, project, stale, due_passed, unassigned)"
                " VALUES (?, ?, ?, ?, ?)",
                [(day.isoformat(), c.project, c.stale, c.due_passed, c.unassigned) for c in counts],
            )

    def counts(self, since: date) -> list[DayCount]:
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT day, project, stale, due_passed, unassigned FROM board_counts"
                " WHERE day >= ? ORDER BY day, project",
                (since.isoformat(),),
            ).fetchall()
        return [
            DayCount(
                date.fromisoformat(row["day"]),
                row["project"],
                row["stale"],
                row["due_passed"],
                row["unassigned"],
            )
            for row in rows
        ]
