"""Was die Anwendung „Tickets“ selbst speichert: die über das Portal angelegten Aufgaben."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from ..db import Database, from_db_timestamp, to_db_timestamp, utc_now


@dataclass(frozen=True)
class Order:
    id: int
    created_at: datetime
    username: str
    work_item_id: int
    project: str
    parent_id: int
    path: str
    """Der Weg vom Epic bis zum übergeordneten Element, zum Nachlesen."""
    title: str
    tenants: tuple[str, ...]
    assigned_to: str
    task_id: int | None = None
    """Seit 3.47.0: die Aufgabe (Anwendung Aufgaben), aus der heraus das Ticket entstand."""


def _own(owner: str | None, lead: str = " WHERE") -> tuple[str, tuple[str, ...]]:
    """Bedingung „selbst angelegt“; ohne ``owner`` (Admin) keine."""
    if owner is None:
        return "", ()
    return f"{lead} username = ? COLLATE NOCASE", (owner,)


class TicketRepository:
    def __init__(self, database: Database) -> None:
        self._db = database

    def record(
        self,
        *,
        username: str,
        work_item_id: int,
        project: str,
        parent_id: int,
        path: str,
        title: str,
        tenants: tuple[str, ...],
        assigned_to: str,
        task_id: int | None = None,
    ) -> int:
        with self._db.transaction() as conn:
            # Die Aufgabe über eine Unterabfrage: Wurde sie inzwischen gelöscht, bleibt der
            # Eintrag ohne Aufgabe, statt am Fremdschlüssel zu scheitern.
            cursor = conn.execute(
                "INSERT INTO ticket_orders (created_at, username, work_item_id, project,"
                " parent_id, path, title, tenants, assigned_to, task_id)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, (SELECT id FROM tasks WHERE id = ?))",
                (
                    to_db_timestamp(utc_now()),
                    username,
                    work_item_id,
                    project,
                    parent_id,
                    path,
                    title,
                    ", ".join(tenants),
                    assigned_to,
                    task_id,
                ),
            )
            return int(cursor.lastrowid or 0)

    def orders(self, limit: int = 200, *, owner: str | None = None) -> list[Order]:
        """Die neuesten Einträge. Mit ``owner`` nur, was dieser Benutzer selbst angelegt hat
        (seit 4.7.0); verglichen wird wie bei ``users.username`` ohne Groß-/Kleinschreibung."""
        where, values = _own(owner)
        with self._db.connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM ticket_orders{where} ORDER BY id DESC LIMIT ?",  # noqa: S608
                (*values, limit),
            ).fetchall()
        return [self._order(row) for row in rows]

    def for_task(self, task_id: int) -> list[Order]:
        """Tickets, die aus dieser Aufgabe heraus angelegt wurden, die neuesten zuerst."""
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM ticket_orders WHERE task_id = ? ORDER BY id DESC", (task_id,)
            ).fetchall()
        return [self._order(row) for row in rows]

    def order(self, order_id: int, *, owner: str | None = None) -> Order | None:
        """Ein Eintrag; mit ``owner`` nur der eigene, ein fremder ist wie ein unbekannter."""
        where, values = _own(owner, " AND")
        with self._db.connect() as conn:
            row = conn.execute(
                f"SELECT * FROM ticket_orders WHERE id = ?{where}",  # noqa: S608
                (order_id, *values),
            ).fetchone()
        return self._order(row) if row else None

    @staticmethod
    def _order(row) -> Order:
        return Order(
            id=row["id"],
            created_at=from_db_timestamp(row["created_at"]),
            username=row["username"],
            work_item_id=row["work_item_id"],
            project=row["project"],
            parent_id=row["parent_id"],
            path=row["path"],
            title=row["title"],
            tenants=tuple(part.strip() for part in row["tenants"].split(",") if part.strip()),
            assigned_to=row["assigned_to"],
            task_id=row["task_id"],
        )
