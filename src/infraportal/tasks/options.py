"""Aufgaben: eigene Einstellungen je Benutzer, die keine Benachrichtigung betreffen.

Bisher eine: was „Meine Aufgaben“ zeigt - die eigenen Aufgaben (Vorgabe, auch ohne Zeile), die
eigenen Tickets aus Azure DevOps oder beides in einer Ansicht.
Gemerkt wird die Wahl in der Datenbank, nicht im Browser.
"""

from __future__ import annotations

from ..db import Database, to_db_timestamp, utc_now

CONTENT_TASKS = "aufgaben"
CONTENT_TICKETS = "tickets"
CONTENT_BOTH = "beides"
CONTENTS = {CONTENT_TASKS: "Aufgaben", CONTENT_TICKETS: "Tickets", CONTENT_BOTH: "Beides"}
"""Wahl und Aufschrift des Knopfs, in der Reihenfolge der Anzeige."""


def with_tickets(content: str) -> bool:
    """Zeigt diese Wahl Tickets? Nur dann fragt das Portal Azure DevOps."""
    return content in (CONTENT_TICKETS, CONTENT_BOTH)


class OptionStore:
    def __init__(self, database: Database) -> None:
        self._db = database

    def content(self, user_id: int) -> str:
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT mine_content FROM task_user_options WHERE user_id = ?", (user_id,)
            ).fetchone()
        return row["mine_content"] if row and row["mine_content"] in CONTENTS else CONTENT_TASKS

    def set_content(self, user_id: int, content: str) -> str:
        """Merkt die Wahl; liefert die bisherige."""
        if content not in CONTENTS:
            raise ValueError("unbekannte Wahl")
        with self._db.transaction() as conn:
            row = conn.execute(
                "SELECT mine_content FROM task_user_options WHERE user_id = ?", (user_id,)
            ).fetchone()
            before = (
                row["mine_content"] if row and row["mine_content"] in CONTENTS else CONTENT_TASKS
            )
            conn.execute(
                "INSERT INTO task_user_options (user_id, mine_content, updated_at)"
                " VALUES (?, ?, ?) ON CONFLICT (user_id) DO UPDATE SET"
                " mine_content = excluded.mine_content, updated_at = excluded.updated_at",
                (user_id, content, to_db_timestamp(utc_now())),
            )
        return before
