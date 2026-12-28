"""Software der Systeme, ihr Verlauf (``system_changes``) und die Revisionen je Server."""

from __future__ import annotations

from datetime import datetime

from ...db import from_db_timestamp
from ..models import Change, RevisionRow, Software
from ._base import RepositoryBase


class ChangesMixin(RepositoryBase):
    """Bereich von ``SystemRepository``: Software und Verlauf."""

    def revisions(self) -> list[RevisionRow]:
        """Betriebssystem, Build und Revision aller Server, für den Vergleich der Revisionen
        auf der Seite eines Servers, ohne alle Server ganz zu laden (seit 2.5.1)."""
        with self._db.connect() as conn:
            return [
                RevisionRow(r["os_family"], r["os_build"], r["os_revision"])
                for r in conn.execute("SELECT os_family, os_build, os_revision FROM systems")
            ]

    def revision_first_seen(self) -> dict[tuple[str, str], datetime]:
        """Seit wann eine Revision je Build bekannt ist (seit 2.1.0)."""
        with self._db.connect() as conn:
            rows = conn.execute("SELECT build, revision, first_seen FROM os_revisions").fetchall()
        return {(r["build"], r["revision"]): from_db_timestamp(r["first_seen"]) for r in rows}

    def software(self, system_id: int) -> list[Software]:
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT name, version, publisher, installed FROM system_software"
                " WHERE system_id = ? ORDER BY name COLLATE NOCASE, version",
                (system_id,),
            ).fetchall()
        return [Software(r["name"], r["version"], r["publisher"], r["installed"]) for r in rows]

    def changes(self, system_id: int, limit: int = 500) -> list[Change]:
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT id, changed_at, kind, name, old_version, new_version FROM system_changes"
                " WHERE system_id = ? ORDER BY changed_at DESC, id DESC LIMIT ?",
                (system_id, limit),
            ).fetchall()
        return [
            Change(
                r["id"],
                from_db_timestamp(r["changed_at"]),
                r["kind"],
                r["name"],
                r["old_version"],
                r["new_version"],
            )
            for r in rows
        ]
