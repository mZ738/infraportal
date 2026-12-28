"""Wiederkehrende Aufgaben speichern und die Folgeaufgabe anlegen (seit 3.47.0).

Die Rechnung mit dem Datum steht in ``tasks/recurrence.py``. Die Folgeaufgabe entsteht in
derselben Transaktion wie das Erledigen (``_recur``, aufgerufen vom Kern und vom
Ticket-Abgleich).
"""

from __future__ import annotations

import sqlite3
from datetime import date, datetime

from ...db import inserted_id, to_db_timestamp
from ..models import (
    FIELD_CREATED,
    FIELD_RECURRENCE,
    FIELD_SUCCESSOR,
    STATUS_DONE,
    STATUS_OPEN,
    Task,
)
from ..recurrence import ANCHORED, RECUR_NONE, RECURRENCE_TITLES, next_due
from ..repositories.base import TaskRepositoryBase
from ..repositories.queries import _day


def _anchor(recurrence: str, due_on: date | None) -> int | None:
    """Tag im Monat, an dem eine monatliche oder jährliche Aufgabe fällig sein soll."""
    return due_on.day if recurrence in ANCHORED and due_on is not None else None


class TaskRecurrence(TaskRepositoryBase):
    """Wiederholung ändern oder beenden, Folgeaufgabe anlegen."""

    def stop_recurrence(self, task: Task, *, actor: str, now: datetime) -> None:
        """„Wiederholung beenden“: Die Aufgabe bleibt, es entsteht keine Folgeaufgabe mehr."""
        with self._db.transaction() as conn:
            self._recurrence(conn, task, RECUR_NONE, task.due_on, actor, now)

    def _recurrence(
        self,
        conn: sqlite3.Connection,
        task: Task,
        recurrence: str,
        due_on: date | None,
        actor: str,
        now: datetime,
    ) -> None:
        """Wiederholung speichern. Der Tag im Monat richtet sich neu aus, sobald Fälligkeit
        oder Wiederholung von Hand geändert werden; sonst bleibt er (31 bleibt 31)."""
        if recurrence == task.recurrence and due_on == task.due_on:
            return
        conn.execute(
            "UPDATE tasks SET recurrence = ?, recurrence_day = ?, updated_at = ? WHERE id = ?",
            (recurrence, _anchor(recurrence, due_on), to_db_timestamp(now), task.id),
        )
        if recurrence != task.recurrence:
            self._event(
                conn,
                task.id,
                now,
                actor,
                FIELD_RECURRENCE,
                RECURRENCE_TITLES.get(task.recurrence, task.recurrence),
                RECURRENCE_TITLES.get(recurrence, recurrence),
            )

    def _recur(
        self,
        conn: sqlite3.Connection,
        task_id: int,
        actor: str,
        now: datetime,
        actor_id: int | None,
        today: date | None,
    ) -> int | None:
        """Die Folgeaufgabe einer eben erledigten, wiederkehrenden Aufgabe anlegen.

        Liest den gespeicherten Stand (auch was dasselbe Formular gerade geändert hat) und
        legt höchstens eine an: ``recurred_at`` merkt, dass es sie gab, auch wenn die
        Aufgabe wieder geöffnet und erneut erledigt oder die Folgeaufgabe gelöscht wird.
        Übernommen werden Titel, Beschreibung, Sachgebiet, verantwortliche Person,
        Mitwirkende, Priorität, Mandant, Wiederholung und die Punkte der Checkliste ohne
        Haken; nicht Kommentare, Tickets, an Tickets gebundene Punkte, Verlauf und
        Fortschritt (sie beginnt bei 0 %).
        Als „zugewiesen von“ gilt, wer erledigt hat: Erledigt die Person selbst, zählt die
        Folgeaufgabe in der Tagesübersicht nicht als neu zugewiesen.
        """
        row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if (
            row is None
            or row["status"] != STATUS_DONE
            or not row["recurrence"]
            or row["recurred_at"]
            or not row["due_on"]
        ):
            return None
        stamp = to_db_timestamp(now)
        day = today or now.date()
        due = next_due(_day(row["due_on"]) or day, row["recurrence"], day, row["recurrence_day"])
        assigned = row["assignee_id"] is not None
        cursor = conn.execute(
            "INSERT INTO tasks (title, description, team, assignee_id, status, due_on, priority,"
            " tenants, created_by, created_at, updated_at, assigned_at, assigned_by_id,"
            " recurrence, recurrence_day, follows_id)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                row["title"],
                row["description"],
                row["team"],
                row["assignee_id"],
                STATUS_OPEN,
                due.isoformat(),
                row["priority"],
                row["tenants"],
                actor,
                stamp,
                stamp,
                stamp if assigned else None,
                actor_id if assigned else None,
                row["recurrence"],
                row["recurrence_day"],
                task_id,
            ),
        )
        new_id = inserted_id(cursor)
        conn.execute(
            "INSERT INTO task_checklist (task_id, position, text, done)"
            " SELECT ?, position, text, 0 FROM task_checklist WHERE task_id = ?"
            " AND ticket IS NULL ORDER BY position, id",
            (new_id, task_id),
        )
        conn.execute(
            "INSERT INTO task_contributors (task_id, user_id, added_at, added_by_id)"
            " SELECT ?, user_id, ?, ? FROM task_contributors WHERE task_id = ?",
            (new_id, stamp, actor_id, task_id),
        )
        conn.execute("UPDATE tasks SET recurred_at = ? WHERE id = ?", (stamp, task_id))
        text = f"#{new_id}, fällig {due:%d.%m.%Y}"
        self._event(conn, task_id, now, actor, FIELD_SUCCESSOR, "", text)
        self._event(conn, new_id, now, actor, FIELD_CREATED, "", f"folgt auf #{task_id}")
        self._relink(conn, new_id)
        return new_id
