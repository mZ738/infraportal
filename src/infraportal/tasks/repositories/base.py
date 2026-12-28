"""Gemeinsamer Unterbau der Teilklassen von ``TaskRepository``.

Hält die Datenbank und die Hilfen, die jeder schreibende Bereich in seiner Transaktion braucht:
Verlauf (``_event``), ``#``-Verweise (``_relink``) und Änderungszeit (``_touch``).
"""

from __future__ import annotations

import sqlite3
from datetime import datetime

from ...db import Database, to_db_timestamp
from ...tasklinks import parse


class TaskRepositoryBase:
    """Datenbank und gemeinsame Hilfen; ``TaskRepository`` setzt sich darauf zusammen."""

    def __init__(self, database: Database) -> None:
        self._db = database

    # --- Schreiben -------------------------------------------------------------------------

    @staticmethod
    def _relink(conn: sqlite3.Connection, task_id: int) -> None:
        """``task_links`` der Aufgabe aus Titel, Beschreibung und Kommentaren neu berechnen."""
        row = conn.execute(
            "SELECT title, description FROM tasks WHERE id = ?", (task_id,)
        ).fetchone()
        conn.execute("DELETE FROM task_links WHERE task_id = ?", (task_id,))
        if row is None:
            return
        comments = conn.execute(
            "SELECT text FROM task_comments WHERE task_id = ? ORDER BY id", (task_id,)
        ).fetchall()
        refs = parse(row["title"], row["description"], *(comment[0] for comment in comments))
        conn.executemany(
            "INSERT OR IGNORE INTO task_links (task_id, kind, target_id) VALUES (?, ?, ?)",
            [(task_id, ref.prefix, ref.id) for ref in refs],
        )

    @staticmethod
    def _event(
        conn: sqlite3.Connection,
        task_id: int,
        now: datetime,
        actor: str,
        field: str,
        old: str,
        new: str,
    ) -> None:
        conn.execute(
            "INSERT INTO task_events (task_id, at, actor, field, old_value, new_value)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (task_id, to_db_timestamp(now), actor, field, old, new),
        )

    @staticmethod
    def _touch(conn: sqlite3.Connection, task_id: int, now: datetime) -> None:
        conn.execute(
            "UPDATE tasks SET updated_at = ? WHERE id = ?", (to_db_timestamp(now), task_id)
        )
