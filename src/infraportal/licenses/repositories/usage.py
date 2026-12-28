"""Meldungen per API, Verlauf der Nutzung und weitere Kennzahlen einer Lizenz.

Teil der Klasse ``LicenseRepository`` (``licenses/repository.py``).
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from datetime import datetime, timedelta

from ...db import Database, from_db_timestamp, to_db_timestamp, utc_now
from ..models import KIND_OTHER, FigurePoint, ReportedLicense, UsagePoint
from ._rows import _moment


class UsageMixin:
    """Meldungen und Verlauf der Nutzung; ``_db`` setzt ``LicenseRepository``."""

    _db: Database

    # -- Meldungen per API (seit 3.42.0) -----------------------------------------------------

    def apply_report(
        self, source: str, entries: Sequence[ReportedLicense], now: datetime | None = None
    ) -> tuple[int, int]:
        """Meldung eines Skripts übernehmen: (neu angelegt, aktualisiert).

        Zuordnung über (source, key). Neu: Produkt = gemeldetes Produkt, sonst der Name, Art
        „sonstige“. Danach ändert eine Meldung gekauft/genutzt (fehlt ein Wert, bleibt der alte),
        den Zeitpunkt der Meldung und seit 3.46.0 die gelieferten Felder aus REPORTABLE_FIELDS;
        Mandant und Sachgebiet nur, solange sie leer sind. Zuständige, Server und alles andere
        pflegt man im Portal. Ein Punkt im Verlauf entsteht wie beim Formular nur, wenn sich eine
        Zahl ändert."""
        stamp = to_db_timestamp(now or utc_now())
        added = updated = 0
        with self._db.transaction() as conn:
            for entry in entries:
                row = conn.execute(
                    "SELECT id, purchased, used, tenants, team FROM licenses"
                    " WHERE source = ? AND source_key = ?",
                    (source, entry.key),
                ).fetchone()
                given = entry.given()
                fields = ",".join(given)
                if row is None:
                    cursor = conn.execute(
                        "INSERT INTO licenses (product, vendor, kind, purchased, used, ends_on,"
                        " license_number, tenants, team, report_fields, source, source_key,"
                        " reported_at, created_at, updated_at)"
                        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            given.get("product", entry.name),
                            given.get("vendor", ""),
                            KIND_OTHER,
                            entry.purchased,
                            entry.used,
                            given.get("ends_on"),
                            given.get("license_number", ""),
                            entry.tenants or "",
                            entry.team or "",
                            fields,
                            source,
                            entry.key,
                            stamp,
                            stamp,
                            stamp,
                        ),
                    )
                    self._record_usage(
                        conn, int(cursor.lastrowid or 0), stamp, entry.purchased, entry.used
                    )
                    self._record_figures(conn, int(cursor.lastrowid or 0), stamp, entry.figures)
                    added += 1
                    continue
                purchased = row["purchased"] if entry.purchased is None else entry.purchased
                used = row["used"] if entry.used is None else entry.used
                if (purchased, used) != (row["purchased"], row["used"]):
                    self._record_usage(conn, row["id"], stamp, purchased, used)
                self._record_figures(conn, row["id"], stamp, entry.figures)
                # Spaltennamen nur aus REPORTABLE_FIELDS (ReportedLicense.given), nie aus der
                # Meldung selbst.
                columns = [f"{name} = ?" for name in given]
                params: list[object] = list(given.values())
                for name in ("tenants", "team"):
                    value = getattr(entry, name)
                    if value and not row[name]:
                        columns.append(f"{name} = ?")
                        params.append(value)
                conn.execute(
                    "UPDATE licenses SET purchased = ?, used = ?, reported_at = ?,"  # noqa: S608
                    f" report_fields = ?{''.join(', ' + column for column in columns)}"
                    " WHERE id = ?",
                    (purchased, used, stamp, fields, *params, row["id"]),
                )
                updated += 1
        return added, updated

    # -- Verlauf der Nutzung (seit 3.42.0) ---------------------------------------------------

    @staticmethod
    def _record_usage(
        conn: sqlite3.Connection,
        license_id: int,
        moment: str,
        purchased: int | None,
        used: int | None,
    ) -> None:
        conn.execute(
            "INSERT INTO license_usage_history (license_id, recorded_at, purchased, used)"
            " VALUES (?, ?, ?, ?)",
            (license_id, moment, purchased, used),
        )

    @staticmethod
    def _record_figures(
        conn: sqlite3.Connection, license_id: int, moment: str, figures: Sequence[tuple[str, int]]
    ) -> None:
        """Seit 3.50.0: je Kennzahl ein Punkt, wenn es sie noch nicht gibt oder der Wert sich
        geändert hat. Eine Kennzahl, die eine Meldung nicht mehr nennt, bleibt mit ihrem letzten
        Wert stehen."""
        for name, value in figures:
            last = conn.execute(
                "SELECT value FROM license_figures WHERE license_id = ? AND name = ?"
                " ORDER BY recorded_at DESC, id DESC LIMIT 1",
                (license_id, name),
            ).fetchone()
            if last is None or last["value"] != value:
                conn.execute(
                    "INSERT INTO license_figures (license_id, name, value, recorded_at)"
                    " VALUES (?, ?, ?, ?)",
                    (license_id, name, value, moment),
                )

    def figure_history(self, license_id: int) -> list[FigurePoint]:
        """Punkte der weiteren Kennzahlen einer Lizenz, neueste zuerst (seit 3.50.0)."""
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT recorded_at, name, value FROM license_figures"
                " WHERE license_id = ? ORDER BY recorded_at DESC, id DESC",
                (license_id,),
            ).fetchall()
        points: list[FigurePoint] = []
        for row in rows:
            moment = _moment(row["recorded_at"])
            if moment is not None:
                points.append(FigurePoint(at=moment, name=row["name"], value=row["value"]))
        return points

    def latest_figures(self) -> dict[int, list[tuple[str, int]]]:
        """Je Lizenz die aktuellen Werte ihrer Kennzahlen, nach Name (Liste, seit 3.50.0)."""
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT f.license_id, f.name, f.value FROM license_figures f WHERE f.id = ("
                "SELECT l.id FROM license_figures l WHERE l.license_id = f.license_id"
                " AND l.name = f.name ORDER BY l.recorded_at DESC, l.id DESC LIMIT 1)"
                " ORDER BY f.name COLLATE NOCASE, f.name"
            ).fetchall()
        figures: dict[int, list[tuple[str, int]]] = {}
        for row in rows:
            figures.setdefault(row["license_id"], []).append((row["name"], row["value"]))
        return figures

    def usage_history(self, license_id: int) -> list[UsagePoint]:
        """Punkte einer Lizenz, neueste zuerst."""
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT recorded_at, purchased, used FROM license_usage_history"
                " WHERE license_id = ? ORDER BY recorded_at DESC, id DESC",
                (license_id,),
            ).fetchall()
        return [
            UsagePoint(from_db_timestamp(row["recorded_at"]), row["purchased"], row["used"])
            for row in rows
        ]

    def prune_usage_history(self, days: int, now: datetime | None = None) -> int:
        """Punkte älter als ``days`` Tage löschen (0 = nichts löschen). Je Lizenz bleibt der
        letzte Punkt vor der Grenze, damit der Verlauf an der Grenze nicht abreißt."""
        if days <= 0:
            return 0
        limit = to_db_timestamp((now or utc_now()) - timedelta(days=days))
        with self._db.transaction() as conn:
            cursor = conn.execute(
                "DELETE FROM license_usage_history WHERE recorded_at < ? AND id NOT IN ("
                " SELECT MAX(id) FROM license_usage_history WHERE recorded_at < ?"
                " GROUP BY license_id)",
                (limit, limit),
            )
            # Seit 3.50.0 ebenso die weiteren Kennzahlen, je Lizenz und Name.
            figures = conn.execute(
                "DELETE FROM license_figures WHERE recorded_at < ? AND id NOT IN ("
                " SELECT MAX(id) FROM license_figures WHERE recorded_at < ?"
                " GROUP BY license_id, name)",
                (limit, limit),
            )
            return cursor.rowcount + figures.rowcount
