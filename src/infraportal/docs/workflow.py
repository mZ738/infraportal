"""Dokumentation: Änderungsanträge, gemeldete Fehler, „hilfreich?“ und Beobachten.

Alles hängt per Fremdschlüssel an ``docs``; die Einschränkung nach Sachgebiet (teamscope.py)
gilt damit von selbst.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime

from ..db import Database, from_db_timestamp, inserted_id, to_db_timestamp

CHANGE_OPEN = "offen"
CHANGE_ACCEPTED = "angenommen"
CHANGE_REJECTED = "abgelehnt"
CHANGE_WITHDRAWN = "zurueckgezogen"
CHANGE_TITLES = {
    CHANGE_OPEN: "offen",
    CHANGE_ACCEPTED: "angenommen",
    CHANGE_REJECTED: "abgelehnt",
    CHANGE_WITHDRAWN: "zurückgezogen",
}
MAX_REPORT = 1000
MAX_NOTE = 300


@dataclass(frozen=True)
class Change:
    id: int
    doc_id: int
    doc_title: str
    doc_path: str
    team: str
    author: str
    author_id: int | None
    base_digest: str
    text: str
    comment: str
    status: str
    created_at: datetime
    decided_by: str
    decided_at: datetime | None
    decision_note: str

    @property
    def is_open(self) -> bool:
        return self.status == CHANGE_OPEN

    @property
    def status_title(self) -> str:
        return CHANGE_TITLES.get(self.status, self.status)


@dataclass(frozen=True)
class Report:
    id: int
    doc_id: int
    doc_title: str
    doc_path: str
    team: str
    author: str
    text: str
    created_at: datetime
    closed_at: datetime | None
    closed_by: str
    closed_note: str


@dataclass(frozen=True)
class Votes:
    helpful: int = 0
    not_helpful: int = 0
    own: bool | None = None
    """Die eigene Stimme; None = noch keine."""


@dataclass(frozen=True)
class Watched:
    doc_id: int
    title: str
    path: str
    team: str
    modified_at: datetime | None
    changed: bool
    """Geändert, seit der Benutzer das Dokument zuletzt geöffnet hat."""


_CHANGE = (
    "SELECT c.id, c.doc_id, d.title AS doc_title, d.path AS doc_path, d.team, c.author,"
    " c.author_id, c.base_digest, c.text, c.comment, c.status, c.created_at, c.decided_by,"
    " c.decided_at, c.decision_note FROM doc_changes c JOIN docs d ON d.id = c.doc_id"
)
_REPORT = (
    "SELECT f.id, f.doc_id, d.title AS doc_title, d.path AS doc_path, d.team, f.author, f.text,"
    " f.created_at, f.closed_at, f.closed_by, f.closed_note"
    " FROM doc_feedback f JOIN docs d ON d.id = f.doc_id"
)


def _change(row: sqlite3.Row) -> Change:
    return Change(
        id=row["id"],
        doc_id=row["doc_id"],
        doc_title=row["doc_title"],
        doc_path=row["doc_path"],
        team=row["team"],
        author=row["author"],
        author_id=row["author_id"],
        base_digest=row["base_digest"],
        text=row["text"],
        comment=row["comment"],
        status=row["status"],
        created_at=from_db_timestamp(row["created_at"]),
        decided_by=row["decided_by"],
        decided_at=from_db_timestamp(row["decided_at"]) if row["decided_at"] else None,
        decision_note=row["decision_note"],
    )


def _report(row: sqlite3.Row) -> Report:
    return Report(
        id=row["id"],
        doc_id=row["doc_id"],
        doc_title=row["doc_title"],
        doc_path=row["doc_path"],
        team=row["team"],
        author=row["author"],
        text=row["text"],
        created_at=from_db_timestamp(row["created_at"]),
        closed_at=from_db_timestamp(row["closed_at"]) if row["closed_at"] else None,
        closed_by=row["closed_by"],
        closed_note=row["closed_note"],
    )


class WorkflowRepository:
    def __init__(self, database: Database) -> None:
        self._db = database

    # --- Änderungsanträge ------------------------------------------------------------------

    def propose(
        self,
        doc_id: int,
        author: str,
        author_id: int,
        base_digest: str,
        text: str,
        comment: str,
        now: datetime,
    ) -> int:
        with self._db.transaction() as conn:
            cursor = conn.execute(
                "INSERT INTO doc_changes (doc_id, author, author_id, base_digest, text, comment,"
                " created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (doc_id, author, author_id, base_digest, text, comment, to_db_timestamp(now)),
            )
            return inserted_id(cursor)

    def change(self, change_id: int) -> Change | None:
        with self._db.connect() as conn:
            row = conn.execute(_CHANGE + " WHERE c.id = ?", (change_id,)).fetchone()
        return _change(row) if row else None

    def changes(self, doc_id: int) -> list[Change]:
        with self._db.connect() as conn:
            rows = conn.execute(
                _CHANGE + " WHERE c.doc_id = ? ORDER BY c.id DESC LIMIT 50", (doc_id,)
            ).fetchall()
        return [_change(row) for row in rows]

    def open_changes(self, team: str = "") -> list[Change]:
        where = " AND d.team = ? COLLATE NOCASE" if team else ""
        with self._db.connect() as conn:
            rows = conn.execute(
                _CHANGE + " WHERE c.status = ?" + where + " ORDER BY c.id LIMIT 500",
                (CHANGE_OPEN, *((team,) if team else ())),
            ).fetchall()
        return [_change(row) for row in rows]

    def decide(self, change_id: int, status: str, by: str, note: str, now: datetime) -> bool:
        """Setzt den Ausgang eines offenen Antrags; False, wenn er nicht mehr offen war."""
        with self._db.transaction() as conn:
            cursor = conn.execute(
                "UPDATE doc_changes SET status = ?, decided_by = ?, decided_at = ?,"
                " decision_note = ? WHERE id = ? AND status = ?",
                (status, by, to_db_timestamp(now), note[:MAX_NOTE], change_id, CHANGE_OPEN),
            )
            return cursor.rowcount > 0

    # --- Gemeldete Fehler ------------------------------------------------------------------

    def report(self, doc_id: int, author: str, text: str, now: datetime) -> int:
        with self._db.transaction() as conn:
            cursor = conn.execute(
                "INSERT INTO doc_feedback (doc_id, author, text, created_at) VALUES (?, ?, ?, ?)",
                (doc_id, author, text[:MAX_REPORT], to_db_timestamp(now)),
            )
            return inserted_id(cursor)

    def reports(self, doc_id: int, *, with_closed: bool = False) -> list[Report]:
        state = "" if with_closed else " AND f.closed_at IS NULL"
        with self._db.connect() as conn:
            rows = conn.execute(
                _REPORT + " WHERE f.doc_id = ?" + state + " ORDER BY f.id DESC LIMIT 50",
                (doc_id,),
            ).fetchall()
        return [_report(row) for row in rows]

    def open_reports(self, team: str = "") -> list[Report]:
        where = " AND d.team = ? COLLATE NOCASE" if team else ""
        with self._db.connect() as conn:
            rows = conn.execute(
                _REPORT + " WHERE f.closed_at IS NULL" + where + " ORDER BY f.id LIMIT 500",
                (team,) if team else (),
            ).fetchall()
        return [_report(row) for row in rows]

    def close_report(self, doc_id: int, report_id: int, by: str, note: str, now: datetime) -> bool:
        with self._db.transaction() as conn:
            cursor = conn.execute(
                "UPDATE doc_feedback SET closed_at = ?, closed_by = ?, closed_note = ?"
                " WHERE id = ? AND doc_id = ? AND closed_at IS NULL",
                (to_db_timestamp(now), by, note[:MAX_NOTE], report_id, doc_id),
            )
            return cursor.rowcount > 0

    # --- Hilfreich? ------------------------------------------------------------------------

    def vote(self, doc_id: int, user_id: int, helpful: bool, now: datetime) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT INTO doc_votes (doc_id, user_id, helpful, voted_at) VALUES (?, ?, ?, ?)"
                " ON CONFLICT (doc_id, user_id) DO UPDATE SET helpful = excluded.helpful,"
                " voted_at = excluded.voted_at",
                (doc_id, user_id, int(helpful), to_db_timestamp(now)),
            )

    def votes(self, doc_id: int, user_id: int) -> Votes:
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT user_id, helpful FROM doc_votes WHERE doc_id = ?", (doc_id,)
            ).fetchall()
        own = next((bool(row["helpful"]) for row in rows if row["user_id"] == user_id), None)
        yes = sum(1 for row in rows if row["helpful"])
        return Votes(yes, len(rows) - yes, own)

    # --- Beobachten ------------------------------------------------------------------------

    def watch(self, doc_id: int, user_id: int, on: bool, now: datetime) -> None:
        stamp = to_db_timestamp(now)
        with self._db.transaction() as conn:
            if on:
                conn.execute(
                    "INSERT OR IGNORE INTO doc_watchers (doc_id, user_id, created_at, seen_at)"
                    " VALUES (?, ?, ?, ?)",
                    (doc_id, user_id, stamp, stamp),
                )
            else:
                conn.execute(
                    "DELETE FROM doc_watchers WHERE doc_id = ? AND user_id = ?", (doc_id, user_id)
                )

    def watches(self, doc_id: int, user_id: int) -> bool:
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM doc_watchers WHERE doc_id = ? AND user_id = ?", (doc_id, user_id)
            ).fetchone()
        return row is not None

    def seen(self, doc_id: int, user_id: int, now: datetime) -> None:
        """Der Benutzer hat das Dokument geöffnet: Es gilt für ihn nicht mehr als geändert."""
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE doc_watchers SET seen_at = ? WHERE doc_id = ? AND user_id = ?",
                (to_db_timestamp(now), doc_id, user_id),
            )

    def watched(self, user_id: int) -> list[Watched]:
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT d.id, d.title, d.path, d.team, d.modified_at, w.seen_at FROM doc_watchers w"
                " JOIN docs d ON d.id = w.doc_id WHERE w.user_id = ? AND d.missing_since IS NULL"
                " ORDER BY d.modified_at DESC, d.title COLLATE NOCASE LIMIT 200",
                (user_id,),
            ).fetchall()
        return [
            Watched(
                row["id"],
                row["title"],
                row["path"],
                row["team"],
                from_db_timestamp(row["modified_at"]) if row["modified_at"] else None,
                bool(row["modified_at"]) and row["modified_at"] > row["seen_at"],
            )
            for row in rows
        ]

    def watcher_ids(self, doc_id: int) -> list[int]:
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT user_id FROM doc_watchers WHERE doc_id = ? ORDER BY user_id", (doc_id,)
            ).fetchall()
        return [row["user_id"] for row in rows]
