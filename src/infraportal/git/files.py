"""Git: feste Nummern für die Dateien auf main, das Ziel von ``#git/files/12``.

Die Tabelle ``git_files`` folgt main: nach jedem neuen Stand und beim Start. Eine Datei behält
ihre Nummer, wenn sie ohne Änderung umbenannt oder verschoben wird; verschwindet sie, bleibt die
Zeile mit ``gone_at`` stehen. Kommt sie an ihrem Pfad zurück, gilt wieder dieselbe Nummer.
"""

from __future__ import annotations

import threading
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime

from .. import teamscope
from ..db import Database, to_db_timestamp
from ..shared import keep
from .store import Store


@dataclass(frozen=True)
class FileRow:
    id: int
    repo: str
    path: str
    gone: bool

    @property
    def parts(self) -> tuple[str, ...]:
        return tuple(self.path.split("/"))


def _renamed(gone: Mapping[str, str], fresh: Mapping[str, str]) -> dict[str, str]:
    """Alter Pfad → neuer Pfad, wo derselbe Inhalt genau einmal verschwand und genau einmal neu
    auftauchte. Bei mehreren gleichen Dateien wird nicht geraten."""
    before, after = Counter(gone.values()), Counter(fresh.values())
    by_blob = {blob: path for path, blob in fresh.items()}
    return {
        path: by_blob[blob] for path, blob in gone.items() if before[blob] == 1 and after[blob] == 1
    }


class FileIndex:
    def __init__(self, database: Database, store: Store) -> None:
        self._db = database
        self._store = store
        # Zwei Stände kurz nacheinander: Der spätere Abgleich liest main erst, wenn der frühere
        # geschrieben hat, sonst könnte der ältere Stand den neueren ersetzen.
        self._lock = keep(database.path, "git.files", threading.Lock)

    # --- Lesen (nach dem Sachgebiet der laufenden Anfrage) ----------------------------------

    def get(self, file_id: int) -> FileRow | None:
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT f.id, r.name, f.path, f.gone_at FROM git_files f"
                " JOIN git_repos r ON r.id = f.repo_id WHERE f.id = ?",
                (file_id,),
            ).fetchone()
        return FileRow(row[0], row[1], row[2], row[3] is not None) if row else None

    def number(self, repo_id: int, parts: tuple[str, ...]) -> int | None:
        """Nummer der Datei an diesem Pfad auf main."""
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT id FROM git_files WHERE repo_id = ? AND path = ? AND gone_at IS NULL",
                (repo_id, "/".join(parts)),
            ).fetchone()
        return int(row[0]) if row else None

    # --- Abgleich ---------------------------------------------------------------------------

    def sync(self, repo_id: int, now: datetime) -> bool:
        """Gleicht die Tabelle mit main ab; True, wenn sich etwas geändert hat."""
        with self._lock, teamscope.unrestricted():
            head = self._store.head(repo_id) or ""
            with self._db.connect() as conn:
                known = conn.execute(
                    "SELECT COALESCE(h.head, '') FROM git_repos r"
                    " LEFT JOIN git_file_heads h ON h.repo_id = r.id WHERE r.id = ?",
                    (repo_id,),
                ).fetchone()
            if known is None or known[0] == head:
                return False
            return self._write(repo_id, head, self._store.files(repo_id, head or None), now)

    def sync_all(self, now: datetime) -> tuple[bool, list[int]]:
        """Alle Repositories: ob sich etwas geändert hat, und welche nicht lesbar waren."""
        with teamscope.unrestricted(), self._db.connect() as conn:
            ids = [int(row[0]) for row in conn.execute("SELECT id FROM git_repos ORDER BY id")]
        changed = False
        failed: list[int] = []
        for repo_id in ids:
            try:
                changed = self.sync(repo_id, now) or changed
            except Exception:  # ein beschädigtes Repository hält die übrigen nicht auf
                failed.append(repo_id)
        return changed, failed

    def _write(self, repo_id: int, head: str, files: Mapping[str, str], now: datetime) -> bool:
        with self._db.transaction() as conn:
            rows = conn.execute(
                "SELECT id, path, blob, gone_at FROM git_files WHERE repo_id = ?", (repo_id,)
            ).fetchall()
            all_known = {row["path"]: row for row in rows}
            present = {path: row for path, row in all_known.items() if row["gone_at"] is None}
            gone = {path: row["blob"] for path, row in present.items() if path not in files}
            # Ein Pfad, den es schon einmal gab, behält seine frühere Nummer.
            fresh = {path: blob for path, blob in files.items() if path not in all_known}
            moved = _renamed(gone, fresh)
            conn.executemany(
                "UPDATE git_files SET path = ? WHERE id = ?",
                [(new, all_known[old]["id"]) for old, new in moved.items()],
            )
            conn.executemany(
                "UPDATE git_files SET gone_at = ? WHERE id = ?",
                [
                    (to_db_timestamp(now), all_known[path]["id"])
                    for path in gone
                    if path not in moved
                ],
            )
            updates = [
                (blob, all_known[path]["id"])
                for path, blob in files.items()
                if path in all_known
                and (all_known[path]["blob"] != blob or all_known[path]["gone_at"] is not None)
            ]
            conn.executemany("UPDATE git_files SET blob = ?, gone_at = NULL WHERE id = ?", updates)
            targets = set(moved.values())
            added = [(repo_id, path, blob) for path, blob in fresh.items() if path not in targets]
            conn.executemany("INSERT INTO git_files (repo_id, path, blob) VALUES (?, ?, ?)", added)
            conn.execute(
                "INSERT OR REPLACE INTO git_file_heads (repo_id, head) VALUES (?, ?)",
                (repo_id, head),
            )
        return bool(gone or updates or added)
