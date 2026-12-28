"""Gemeinsame Grundlage der Bereiche, aus denen ``SystemRepository`` besteht."""

from __future__ import annotations

from ...db import Database


class RepositoryBase:
    """Hält die Datenbank; jeder Bereich erbt davon."""

    def __init__(self, database: Database) -> None:
        self._db = database

    @property
    def database(self) -> Database:
        """Für Nachbarn, die eigene Tabellen zum System lesen (z. B. Prüfungen, seit 3.9.0)."""
        return self._db
