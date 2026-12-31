"""Dokumentation: Dokumente, die auf eine Datei im Git verweisen (``#git/files/12``).

Ändert sich die Datei auf main, gilt das Dokument wieder als ungeprüft, und die zuständige Person
bekommt eine Aufgabe. „Als geprüft bestätigen“ erledigt sie.

Verglichen werden gespeicherte Stände, keine Ereignisse: ``doc_code_refs`` hält je Verweis den
Inhalt fest, den die Prüfung zuletzt kannte. Der Abgleich läuft gleich nach jedem neuen Stand und
dazu stündlich; geht ein Aufruf verloren, holt der nächste ihn nach. Die Tabelle ``git_files``
führt die Anwendung Git; gelesen wird sie hier nur per SQL.
"""

from __future__ import annotations

import threading
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Protocol

from .. import teamscope
from ..db import Database, to_db_timestamp
from ..shared import keep
from ..tasklinks import Ref
from .codelinks import FILE_REF, FILE_STATE, UNKNOWN
from .repository import REMIND_DAYS, STATUS_CHECKED, STATUS_UNCHECKED

ACTOR = "Dokumentation"


@dataclass(frozen=True)
class CodeTask:
    """Die Aufgabe, die beim Ändern einer Datei entsteht."""

    doc_id: int
    title: str
    team: str
    owner_id: int
    files: tuple[Ref, ...]
    due_on: date


class CodeTaskBridge(Protocol):
    def create_for_code(self, wanted: CodeTask) -> int: ...

    def is_open(self, task_id: int) -> bool: ...

    def finish(self, task_id: int, by: str) -> None: ...


class CodeWatch:
    def __init__(self, database: Database, bridge: CodeTaskBridge | None) -> None:
        self._db = database
        self._bridge = bridge
        self._lock = keep(database.path, "docs.code", threading.Lock)

    def changed(self, doc_id: int) -> list[Ref]:
        """Dateien, die sich seit der letzten Prüfung des Dokuments geändert haben."""
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT file_id FROM doc_code_refs WHERE doc_id = ? AND changed_at IS NOT NULL"
                " ORDER BY changed_at DESC, file_id",
                (doc_id,),
            ).fetchall()
        return [Ref(FILE_REF, int(row[0])) for row in rows]

    def check(self, today: date, now: datetime) -> int:
        """Vergleicht alle Verweise mit main; liefert, wie viele Aufgaben entstanden sind.

        Ohne Einschränkung nach Sachgebiet: Wer den Stand ins Git bringt, muss das Dokument
        nicht sehen dürfen."""
        with self._lock, teamscope.unrestricted():
            return self._assign(self._mark(now), today, now)

    def _mark(self, now: datetime) -> set[int]:
        """Hält geänderte Dateien fest und setzt „geprüft“ zurück; die Dokumente dazu."""
        stamp = to_db_timestamp(now)
        found: set[int] = set()
        with self._db.transaction() as conn:
            rows = conn.execute(
                f"SELECT c.doc_id, c.file_id, c.blob, {FILE_STATE} AS today"  # noqa: S608 - feste Texte
                " FROM doc_code_refs c JOIN docs d ON d.id = c.doc_id"
                " LEFT JOIN git_files f ON f.id = c.file_id"
                " WHERE d.missing_since IS NULL AND d.archived_at IS NULL"
                f" AND c.blob <> {FILE_STATE}"
            ).fetchall()
            for row in rows:
                # Von „unbekannt“ aus ist nichts geändert: Die Nummer gibt es erst jetzt.
                known = row["blob"] != UNKNOWN
                conn.execute(
                    "UPDATE doc_code_refs SET blob = ?, changed_at = COALESCE(?, changed_at)"
                    " WHERE doc_id = ? AND file_id = ?",
                    (row["today"], stamp if known else None, row["doc_id"], row["file_id"]),
                )
                if known:
                    found.add(row["doc_id"])
            conn.executemany(
                "UPDATE docs SET status = ?, updated_at = ? WHERE id = ? AND status = ?",
                [(STATUS_UNCHECKED, stamp, doc_id, STATUS_CHECKED) for doc_id in sorted(found)],
            )
        return found

    def _assign(self, fresh: set[int], today: date, now: datetime) -> int:
        if self._bridge is None:
            return 0
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT d.id, d.title, d.team, d.owner_id, t.task_id, t.owner_id AS had,"
                " t.created_at, MAX(c.changed_at) AS last FROM docs d"
                " JOIN doc_code_refs c ON c.doc_id = d.id AND c.changed_at IS NOT NULL"
                " LEFT JOIN doc_code_tasks t ON t.doc_id = d.id"
                " WHERE d.missing_since IS NULL AND d.archived_at IS NULL"
                " AND d.owner_id IS NOT NULL GROUP BY d.id ORDER BY d.id"
            ).fetchall()
        made = 0
        for row in rows:
            if row["task_id"] is not None:
                if row["had"] != row["owner_id"]:
                    self._bridge.finish(row["task_id"], ACTOR)
                elif self._bridge.is_open(row["task_id"]) or not (
                    row["id"] in fresh or row["last"] > row["created_at"]
                ):
                    # Offen, oder ohne Bestätigung erledigt: Erst die nächste Änderung zählt.
                    continue
            task_id = self._bridge.create_for_code(
                CodeTask(
                    row["id"],
                    row["title"],
                    row["team"],
                    row["owner_id"],
                    tuple(self.changed(row["id"])),
                    today + timedelta(days=REMIND_DAYS),
                )
            )
            with self._db.transaction() as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO doc_code_tasks (doc_id, task_id, owner_id, created_at)"
                    " VALUES (?, ?, ?, ?)",
                    (row["id"], task_id, row["owner_id"], to_db_timestamp(now)),
                )
            made += 1
        return made

    def confirm(self, doc_ids: Sequence[int], by: str) -> None:
        """Der Inhalt stimmt mit den heutigen Dateien überein: nichts mehr offen."""
        done: list[int] = []
        with self._lock:
            with self._db.transaction() as conn:
                for doc_id in doc_ids:
                    conn.execute(
                        "UPDATE doc_code_refs SET changed_at = NULL WHERE doc_id = ?", (doc_id,)
                    )
                    row = conn.execute(
                        "SELECT task_id FROM doc_code_tasks WHERE doc_id = ?", (doc_id,)
                    ).fetchone()
                    conn.execute("DELETE FROM doc_code_tasks WHERE doc_id = ?", (doc_id,))
                    if row is not None:
                        done.append(row["task_id"])
            if self._bridge is not None:
                for task_id in done:
                    self._bridge.finish(task_id, by)
