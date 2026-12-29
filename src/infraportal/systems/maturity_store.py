"""Server / Systeme: was der Reifegrad aus der Datenbank liest und dort festhält.

``maturity`` rechnet nur; hier steht das SQL dazu: die Angaben je System, wie sie am Server
eingetragen sind, und der Zählerstand je Tag (``maturity_daily``, seit 3.26.0).
"""

from __future__ import annotations

import sqlite3
from datetime import date

from ..db import Database
from .maturity import BAND_FAIR, BAND_GOOD, BAND_WEAK, Details, Summary


class MaturityStore:
    def __init__(self, database: Database) -> None:
        self._db = database

    def details(self, system_id: int | None = None) -> dict[int, Details] | None:
        """Angaben je System, wie am Server eingetragen (seit 3.63.0 neben dem Sachgebiet auch
        Adresse, Umgebung und Produkt, seit 3.66.0 die verantwortliche Person). Ein System ohne
        Server hat keine. ``None``, wenn sich die Angaben nicht lesen lassen: Die Prüfung zählt
        dann weder dafür noch dagegen. ``system_id`` liest nur ein System."""
        try:
            with self._db.connect() as conn:
                rows = conn.execute(
                    "SELECT s.system_id, s.team, s.environment, s.products, EXISTS ("
                    "SELECT 1 FROM server_addresses a WHERE a.server_id = s.id) AS has_address,"
                    " EXISTS (SELECT 1 FROM system_owners o WHERE o.system_id = s.system_id"
                    " AND o.owner_user_id IS NOT NULL) AS has_owner"
                    " FROM servers s WHERE s.system_id IS NOT NULL"
                    " AND (?1 IS NULL OR s.system_id = ?1)",
                    (system_id,),
                ).fetchall()
        except sqlite3.Error:
            return None
        return {
            row["system_id"]: Details(
                address=bool(row["has_address"]),
                team=row["team"] or "",
                environment=row["environment"] or "",
                products=row["products"] or "",
                owner=bool(row["has_owner"]),
            )
            for row in rows
        }

    def record(self, day: date, summary: Summary) -> None:
        """Zählerstand eines Tages; ein zweiter Aufruf für denselben Tag überschreibt den ersten."""
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO maturity_daily (day, servers, rated, average, good, fair,"
                " weak) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    day.isoformat(),
                    summary.servers,
                    summary.rated,
                    summary.average,
                    summary.bands[BAND_GOOD],
                    summary.bands[BAND_FAIR],
                    summary.bands[BAND_WEAK],
                ),
            )

    def history(self, days: int) -> list[tuple[date, int | None, int]]:
        """(Tag, Durchschnitt, bewertete Server) der letzten Tage, der jüngste zuerst."""
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT day, average, rated FROM maturity_daily ORDER BY day DESC LIMIT ?",
                (days,),
            ).fetchall()
        return [(date.fromisoformat(row["day"]), row["average"], row["rated"]) for row in rows]
