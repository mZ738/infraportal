"""Updates und Patches der Systeme: ausstehende Updates, fehlende Patches, Übersichten."""

from __future__ import annotations

import sqlite3
from datetime import datetime

from ...db import from_db_timestamp, to_db_timestamp
from ..patchsearch import Patch, PatchRow, PatchSummary
from ..updates import PendingUpdate, UpdateCount
from ._base import RepositoryBase


class PatchesMixin(RepositoryBase):
    """Bereich von ``SystemRepository``: Updates und Patches."""

    def pending_updates(self, system_id: int) -> list[PendingUpdate]:
        """Bereitgestellte Updates eines Servers aus dem SCCM-Client (seit 3.59.0)."""

        def moment(value: str | None) -> datetime | None:
            return from_db_timestamp(value) if value else None

        with self._db.connect() as conn:
            return [
                PendingUpdate(
                    r["update_id"],
                    r["article"],
                    r["name"],
                    r["state"],
                    moment(r["deadline"]),
                    moment(r["available_at"]),
                    moment(r["restart_deadline"]),
                    r["error_code"],
                    r["percent"],
                    r["url"],
                )
                for r in conn.execute(
                    "SELECT * FROM system_updates WHERE system_id = ? ORDER BY position",
                    (system_id,),
                )
            ]

    @staticmethod
    def _patch_of(row: sqlite3.Row) -> Patch:
        return Patch(
            row["source"],
            row["article"],
            row["title"],
            bool(row["installed"]),
            installed_on=row["installed_on"],
            scanned_at=from_db_timestamp(row["scanned_at"]) if row["scanned_at"] else None,
        )

    def patch_rows(self, article: str) -> list[PatchRow]:
        """Alle Zeilen zu einem Artikel, über alle Server (Patch-Suche, seit 3.59.0)."""
        with self._db.connect() as conn:
            return [
                PatchRow(r["system_id"], self._patch_of(r))
                for r in conn.execute(
                    "SELECT * FROM system_patches WHERE article = ? COLLATE NOCASE ORDER BY id",
                    (article,),
                )
            ]

    def patch_summaries(self, text: str, limit: int = 200) -> list[PatchSummary]:
        """Patches, deren Titel oder Artikel ``text`` enthält, mit der Zahl der Server, die sie
        als installiert melden oder als fehlend bewerten; die jüngsten Artikel zuerst."""
        wanted = text.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        if not wanted:
            return []
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT article,"
                " COALESCE(MAX(CASE WHEN source = 'sccm' THEN title END), MAX(title)) AS title,"
                " COUNT(DISTINCT CASE WHEN installed = 1 THEN system_id END) AS installed,"
                " COUNT(DISTINCT CASE WHEN installed = 0 THEN system_id END) AS missing"
                " FROM system_patches"
                " WHERE article <> '' AND (title LIKE ? ESCAPE '\\' OR article LIKE ? ESCAPE '\\')"
                " GROUP BY article COLLATE NOCASE"
                " ORDER BY LENGTH(article) DESC, article DESC LIMIT ?",
                (f"%{wanted}%", f"%{wanted}%", limit),
            ).fetchall()
        return [PatchSummary(r["article"], r["title"], r["installed"], r["missing"]) for r in rows]

    def patch_overview(self) -> list[PatchSummary]:
        """Jeder Patch, den ein Server meldet oder der einem Server offen bereitgestellt ist,
        mit der Zahl der Server je Stand (seit 3.64.0). Zuerst, was den meisten Servern fehlt,
        danach die jüngsten Artikel."""
        with self._db.connect() as conn:
            rated = conn.execute(
                "SELECT article,"
                " COALESCE(MAX(CASE WHEN source = 'sccm' THEN title END), MAX(title)) AS title,"
                " COUNT(DISTINCT CASE WHEN installed = 1 THEN system_id END) AS installed,"
                " COUNT(DISTINCT CASE WHEN installed = 0 THEN system_id END) AS missing"
                " FROM system_patches WHERE article <> '' GROUP BY article COLLATE NOCASE"
            ).fetchall()
            offered = conn.execute(
                "SELECT article, COUNT(DISTINCT system_id) AS servers, MAX(name) AS name"
                " FROM system_updates WHERE article <> '' GROUP BY article COLLATE NOCASE"
            ).fetchall()
        deployed = {r["article"].casefold(): (r["servers"], r["name"]) for r in offered}
        result = [
            PatchSummary(
                r["article"],
                r["title"] or deployed.get(r["article"].casefold(), (0, ""))[1],
                r["installed"],
                r["missing"],
                deployed.get(r["article"].casefold(), (0, ""))[0],
            )
            for r in rated
        ]
        known = {patch.article.casefold() for patch in result}
        # Bereitgestellt, aber von keinem Server bewertet: nur die Bereitstellung ist bekannt.
        result += [
            PatchSummary(r["article"], r["name"], 0, 0, r["servers"])
            for r in offered
            if r["article"].casefold() not in known
        ]
        result.sort(key=lambda p: (len(p.article), p.article), reverse=True)
        result.sort(key=lambda p: (p.missing, p.deployed), reverse=True)
        return result

    def patches(self, system_id: int) -> list[Patch]:
        """Alles, was die Quellen zu den Patches dieses Servers sagen (Vergleich)."""
        with self._db.connect() as conn:
            return [
                self._patch_of(r)
                for r in conn.execute(
                    "SELECT * FROM system_patches WHERE system_id = ? ORDER BY id", (system_id,)
                )
            ]

    def missing_patches(self, system_id: int) -> list[Patch]:
        """Was der Scan des SCCM-Clients an diesem Server als fehlend bewertet."""
        with self._db.connect() as conn:
            return [
                self._patch_of(r)
                for r in conn.execute(
                    "SELECT * FROM system_patches WHERE system_id = ? AND source = 'sccm'"
                    " AND installed = 0 ORDER BY LENGTH(article) DESC, article DESC, title",
                    (system_id,),
                )
            ]

    def deployed_states(self, article: str) -> dict[int, int | None]:
        """Je Server der Zustand der Bereitstellung, wenn der Artikel dort offen ist."""
        with self._db.connect() as conn:
            return {
                r["system_id"]: r["state"]
                for r in conn.execute(
                    "SELECT system_id, state FROM system_updates"
                    " WHERE article = ? AND article <> '' ORDER BY position DESC",
                    (article,),
                )
            }

    def update_title(self, article: str) -> str:
        """Name eines bereitgestellten Updates zu einem Artikel, der längste gemeldete; leer,
        wenn es keinem Server offen bereitgestellt ist."""
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT name FROM system_updates WHERE article = ? AND article <> ''"
                " ORDER BY LENGTH(name) DESC, name LIMIT 1",
                (article,),
            ).fetchone()
        return row["name"] if row else ""

    def update_counts(self, now: datetime) -> dict[int, UpdateCount]:
        """Je Server die Zahl der offenen Updates: gesamt, mit Neustart, mit Fehler und mit
        erreichter Frist (Installation noch nicht begonnen, wie ``deadline_reached``)."""
        with self._db.connect() as conn:
            return {
                r["system_id"]: UpdateCount(r["total"], r["restart"], r["failed"], r["due"])
                for r in conn.execute(
                    "SELECT system_id, COUNT(*) AS total,"
                    " COALESCE(SUM(state IN (8, 9, 10)), 0) AS restart,"
                    " COALESCE(SUM(state = 13), 0) AS failed,"
                    " COALESCE(SUM(deadline IS NOT NULL AND deadline <= ?"
                    " AND COALESCE(state, -1) NOT IN (7, 8, 9, 10, 11, 12)), 0) AS due"
                    " FROM system_updates GROUP BY system_id",
                    (to_db_timestamp(now),),
                )
            }
