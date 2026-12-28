"""Server einer Lizenz oder eines Zugangs: Auswahl und Verknüpfung.

Liest die Tabelle ``systems`` der Anwendung „Server / Systeme“ (Bestand in
``tests/kern/test_fremde_tabellen.py``).

Teil der Klasse ``LicenseRepository`` (``licenses/repository.py``).
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable

from ...db import Database
from ..models import SystemRef


class SystemLinksMixin:
    """Server des Inventars und ihre Verknüpfung; ``_db`` setzt ``LicenseRepository``."""

    _db: Database

    def systems(self) -> list[SystemRef]:
        """Alle Server des Inventars, für die Auswahl im Formular."""
        with self._db.connect() as conn:
            rows = conn.execute("SELECT id, name FROM systems ORDER BY name COLLATE NOCASE")
            return [SystemRef(row["id"], row["name"]) for row in rows]

    def system_ids(self, names: Iterable[str]) -> tuple[tuple[int, ...], list[str]]:
        """(Nummern, unbekannte Namen) zu Servernamen; Groß- und Kleinschreibung egal."""
        known = {ref.name.casefold(): ref.id for ref in self.systems()}
        ids: list[int] = []
        unknown: list[str] = []
        for name in names:
            number = known.get(name.strip().casefold())
            if number is None:
                unknown.append(name.strip())
            elif number not in ids:
                ids.append(number)
        return tuple(ids), unknown

    def _links(self, conn: sqlite3.Connection, table: str, column: str) -> dict[int, list]:
        found: dict[int, list[SystemRef]] = {}
        rows = conn.execute(
            f"SELECT l.{column} AS owner, s.id, s.name FROM {table} l"  # noqa: S608 - feste Namen
            " JOIN systems s ON s.id = l.system_id ORDER BY s.name COLLATE NOCASE"
        )
        for row in rows:
            found.setdefault(row["owner"], []).append(SystemRef(row["id"], row["name"]))
        return found

    @staticmethod
    def _set_links(
        conn: sqlite3.Connection, table: str, column: str, owner: int, ids: Iterable[int]
    ) -> None:
        conn.execute(f"DELETE FROM {table} WHERE {column} = ?", (owner,))  # noqa: S608
        conn.executemany(
            f"INSERT OR IGNORE INTO {table} ({column}, system_id)"  # noqa: S608 - feste Namen
            " SELECT ?, id FROM systems WHERE id = ?",
            [(owner, number) for number in ids],
        )
