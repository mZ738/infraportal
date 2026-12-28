"""Checkliste einer Aufgabe: Punkte anlegen, ändern, abhaken, löschen, verschieben.

Ändert die Checkliste den angezeigten Fortschritt, steht das im Verlauf (``_progress_moved``);
die Tickets (``tickets.py``) nutzen das mit.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from datetime import datetime

from ..models import (
    AFTER_REVIEW,
    FIELD_PROGRESS,
    MAX_ITEMS,
    ChecklistItem,
    LimitError,
    percent_of,
    percent_text,
)
from .base import TaskRepositoryBase


class TaskChecklist(TaskRepositoryBase):
    """Punkte der Checkliste ändern, mit Fortschritt im Verlauf."""

    # --- Checkliste ------------------------------------------------------------------------

    @staticmethod
    def _shown(conn: sqlite3.Connection, task_id: int) -> int | None:
        row = conn.execute(
            "SELECT t.status, t.progress,"
            " (SELECT COUNT(*) FROM task_checklist c WHERE c.task_id = t.id),"
            " (SELECT COUNT(*) FROM task_checklist c WHERE c.task_id = t.id AND c.done = 1),"
            " t.after_tickets FROM tasks t WHERE t.id = ?",
            (task_id,),
        ).fetchone()
        if row is None:
            return None
        return percent_of(row[0], row[1], row[2], row[3], review=row[4] == AFTER_REVIEW)

    def _progress_moved(
        self, conn: sqlite3.Connection, task_id: int, before: int | None, now: datetime, actor: str
    ) -> None:
        """Hat die Checkliste den angezeigten Fortschritt geändert, steht das im Verlauf."""
        after = self._shown(conn, task_id)
        if before is not None and after is not None and before != after:
            self._event(
                conn, task_id, now, actor, FIELD_PROGRESS,
                percent_text(before), percent_text(after),
            )  # fmt: skip

    def add_item(self, task_id: int, text: str, *, now: datetime, actor: str = "") -> None:
        with self._db.transaction() as conn:
            before = self._shown(conn, task_id)
            count, top = conn.execute(
                "SELECT COUNT(*), COALESCE(MAX(position), 0) FROM task_checklist WHERE task_id = ?",
                (task_id,),
            ).fetchone()
            if count >= MAX_ITEMS:
                raise LimitError(f"Höchstens {MAX_ITEMS} Punkte je Aufgabe.")
            conn.execute(
                "INSERT INTO task_checklist (task_id, position, text) VALUES (?, ?, ?)",
                (task_id, top + 1, text),
            )
            self._touch(conn, task_id, now)
            self._progress_moved(conn, task_id, before, now, actor)

    def add_items(
        self, task_id: int, texts: Sequence[str], *, now: datetime, actor: str = ""
    ) -> int:
        """Mehrere Punkte ans Ende der Checkliste (seit 3.63.0, aus einer Vorlage): alle oder
        keiner. Passen sie nicht mehr unter ``MAX_ITEMS``, bleibt die Checkliste, wie sie ist."""
        with self._db.transaction() as conn:
            before = self._shown(conn, task_id)
            count, top = conn.execute(
                "SELECT COUNT(*), COALESCE(MAX(position), 0) FROM task_checklist WHERE task_id = ?",
                (task_id,),
            ).fetchone()
            if count + len(texts) > MAX_ITEMS:
                raise LimitError(f"Höchstens {MAX_ITEMS} Punkte je Aufgabe.")
            conn.executemany(
                "INSERT INTO task_checklist (task_id, position, text) VALUES (?, ?, ?)",
                [(task_id, top + offset, text) for offset, text in enumerate(texts, start=1)],
            )
            if texts:
                self._touch(conn, task_id, now)
                self._progress_moved(conn, task_id, before, now, actor)
        return len(texts)

    def rename_item(self, task_id: int, item_id: int, text: str, *, now: datetime) -> str | None:
        """Seit 4.14.0: den Text eines Punkts ändern; Haken, Platz und Ticket bleiben.

        Liefert den bisherigen Text; None, wenn die Aufgabe den Punkt nicht hat. Ist der Text
        derselbe, ändert sich nichts, auch nicht die Änderungszeit der Aufgabe."""
        with self._db.transaction() as conn:
            row = conn.execute(
                "SELECT text FROM task_checklist WHERE id = ? AND task_id = ?", (item_id, task_id)
            ).fetchone()
            if row is None:
                return None
            if row["text"] != text:
                conn.execute("UPDATE task_checklist SET text = ? WHERE id = ?", (text, item_id))
                self._touch(conn, task_id, now)
        return row["text"]

    def toggle_item(
        self, task_id: int, item_id: int, *, now: datetime, actor: str = ""
    ) -> ChecklistItem | None:
        """None, wenn es den Punkt nicht gibt oder er an ein Ticket gebunden ist (den hakt
        nur das Portal ab)."""
        with self._db.transaction() as conn:
            before = self._shown(conn, task_id)
            row = conn.execute(
                "SELECT id, position, text, done FROM task_checklist WHERE id = ? AND task_id = ?"
                " AND ticket IS NULL",
                (item_id, task_id),
            ).fetchone()
            if row is None:
                return None
            conn.execute(
                "UPDATE task_checklist SET done = ? WHERE id = ?",
                (0 if row["done"] else 1, item_id),
            )
            self._touch(conn, task_id, now)
            self._progress_moved(conn, task_id, before, now, actor)
        return ChecklistItem(row["id"], row["position"], row["text"], not row["done"])

    def delete_item(
        self, task_id: int, item_id: int, *, now: datetime, actor: str = ""
    ) -> str | None:
        with self._db.transaction() as conn:
            before = self._shown(conn, task_id)
            row = conn.execute(
                "SELECT text FROM task_checklist WHERE id = ? AND task_id = ?", (item_id, task_id)
            ).fetchone()
            if row is None:
                return None
            conn.execute("DELETE FROM task_checklist WHERE id = ?", (item_id,))
            self._touch(conn, task_id, now)
            self._progress_moved(conn, task_id, before, now, actor)
        return row["text"]

    def move_item(self, task_id: int, item_id: int, *, up: bool, now: datetime) -> bool:
        """Einen Punkt mit seinem Nachbarn tauschen; False, wenn es keinen gibt."""
        with self._db.transaction() as conn:
            rows = conn.execute(
                "SELECT id FROM task_checklist WHERE task_id = ? ORDER BY position, id",
                (task_id,),
            ).fetchall()
            order = [row[0] for row in rows]
            if item_id not in order:
                return False
            index = order.index(item_id)
            other = index - 1 if up else index + 1
            if not 0 <= other < len(order):
                return False
            order[index], order[other] = order[other], order[index]
            conn.executemany(
                "UPDATE task_checklist SET position = ? WHERE id = ?",
                [(number, item) for number, item in enumerate(order, start=1)],
            )
            self._touch(conn, task_id, now)
        return True
