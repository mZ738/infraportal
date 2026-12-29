"""Kommentare an einer Aufgabe, auch die des Portals selbst.

Kommentare zählen gegen ``MAX_COMMENTS``, die des Portals nicht. Jeder Kommentar kann
``#``-Verweise tragen, deshalb rechnen ``add_comment`` und ``delete_comment`` die Verweise neu.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from ...db import to_db_timestamp
from ..models import MAX_COMMENT, MAX_COMMENTS, PORTAL_AUTHOR, LimitError, Mention
from .base import TaskRepositoryBase


class TaskComments(TaskRepositoryBase):
    """Kommentare von Benutzern und vom Portal schreiben und löschen."""

    # --- Kommentare ------------------------------------------------------------------------

    def add_comment(
        self,
        task_id: int,
        *,
        author_id: int,
        author_name: str,
        text: str,
        now: datetime,
        mentions: Sequence[Mention] = (),
    ) -> None:
        with self._db.transaction() as conn:
            count = conn.execute(
                "SELECT COUNT(*) FROM task_comments WHERE task_id = ?", (task_id,)
            ).fetchone()[0]
            if count >= MAX_COMMENTS:
                raise LimitError(f"Höchstens {MAX_COMMENTS} Kommentare je Aufgabe.")
            comment_id = conn.execute(
                "INSERT INTO task_comments (task_id, author_id, author_name, text, created_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (task_id, author_id, author_name, text, to_db_timestamp(now)),
            ).lastrowid
            conn.executemany(
                "INSERT INTO task_comment_mentions (comment_id, start, length, user_id)"
                " VALUES (?, ?, ?, ?)",
                [(comment_id, m.start, m.length, m.user_id) for m in mentions],
            )
            self._touch(conn, task_id, now)
            self._relink(conn, task_id)

    def delete_comment(self, task_id: int, comment_id: int) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "DELETE FROM task_comments WHERE id = ? AND task_id = ?", (comment_id, task_id)
            )
            self._relink(conn, task_id)

    def note_portal(self, task_id: int, text: str, *, now: datetime) -> bool:
        """Kommentar des Portals, z. B. „Server … wurde gelöscht“ (seit 3.65.0). Zählt nicht
        gegen die Obergrenze; False, wenn es die Aufgabe nicht mehr gibt."""
        with self._db.transaction() as conn:
            if conn.execute("SELECT 1 FROM tasks WHERE id = ?", (task_id,)).fetchone() is None:
                return False
            conn.execute(
                "INSERT INTO task_comments (task_id, author_id, author_name, text, created_at)"
                " VALUES (?, NULL, ?, ?, ?)",
                (task_id, PORTAL_AUTHOR, text[:MAX_COMMENT], to_db_timestamp(now)),
            )
            self._touch(conn, task_id, now)
        return True
