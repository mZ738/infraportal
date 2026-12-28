"""Laufzeiten je System (seit 3.72.0): PHP, Java, .NET, wie die letzte Abfrage sie gelesen hat.

Anders als die Software wird der Bestand nicht ersetzt, sondern abgeglichen: Ein Eintrag behält,
wann er zuerst gesehen wurde. Eine Meldung ohne das Feld ``runtimes`` (älteres Skript, kurzer
Lauf) lässt den Stand stehen; nur was das Portal selbst aus den Paketen ableitet (PHP unter
Linux), folgt jeder Meldung.
"""

from __future__ import annotations

import sqlite3

from ...db import from_db_timestamp
from ..models import Report
from ..runtimes import PACKAGE_SOURCES, Runtime, Scan, resolve, sort_key
from ._base import RepositoryBase

_INSERT = (
    "INSERT INTO system_runtimes (system_id, product, cycle, version, vendor, path, origin,"
    " source, in_use, used_by, first_seen, last_seen) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
    " ON CONFLICT (system_id, product, cycle, version, path) DO UPDATE SET"
    " vendor = excluded.vendor, origin = excluded.origin, source = excluded.source,"
    " last_seen = excluded.last_seen"
)
# Wodurch eine Laufzeit genutzt wird, liest nur der Sammelteil: Ohne ihn bleibt es stehen.
_INSERT_WITH_USE = _INSERT + ", in_use = excluded.in_use, used_by = excluded.used_by"
_SELECT = (
    "SELECT system_id, product, cycle, version, vendor, path, origin, source, in_use, used_by,"
    " first_seen, last_seen FROM system_runtimes"
)


def _split(text: str) -> tuple[str, ...]:
    return tuple(part for part in text.split(",") if part)


def _runtime_of(row: sqlite3.Row) -> Runtime:
    return Runtime(
        row["product"],
        row["version"],
        row["cycle"],
        vendor=row["vendor"],
        path=row["path"],
        origin=row["origin"],
        source=row["source"],
        in_use=_split(row["in_use"]),
        used_by=row["used_by"],
        first_seen=from_db_timestamp(row["first_seen"]),
        last_seen=from_db_timestamp(row["last_seen"]),
    )


def store_runtimes(conn: sqlite3.Connection, system_id: int, report: Report, stamp: str) -> None:
    """Gleicht die Laufzeiten eines Systems mit der Meldung ab (Teil von ``store_report``)."""
    scanned = report.runtimes is not None
    found = resolve(report)
    wanted = {(r.product, r.cycle, r.version, r.path) for r in found}
    for row in conn.execute(
        "SELECT id, product, cycle, version, path, source FROM system_runtimes WHERE system_id = ?",
        (system_id,),
    ).fetchall():
        key = (row["product"], row["cycle"], row["version"], row["path"])
        # Ohne den Teil ``runtimes`` weiß die Meldung nur über die Pakete etwas.
        if key not in wanted and (scanned or row["source"] in PACKAGE_SOURCES):
            conn.execute("DELETE FROM system_runtimes WHERE id = ?", (row["id"],))
    conn.executemany(
        _INSERT_WITH_USE if scanned else _INSERT,
        [
            (
                system_id,
                r.product,
                r.cycle,
                r.version,
                r.vendor,
                r.path,
                r.origin,
                r.source,
                ",".join(r.in_use),
                r.used_by,
                stamp,
                stamp,
            )
            for r in found
        ],
    )
    if scanned:
        conn.execute(
            "INSERT INTO system_runtime_scans (system_id, scanned_at, containers) VALUES (?, ?, ?)"
            " ON CONFLICT (system_id) DO UPDATE SET scanned_at = excluded.scanned_at,"
            " containers = excluded.containers",
            (system_id, stamp, ",".join(report.containers)),
        )


class InstalledRuntimesMixin(RepositoryBase):
    """Bereich von ``SystemRepository``: Laufzeiten lesen."""

    def runtimes(self, system_id: int | None = None) -> dict[int, list[Runtime]]:
        """Je System die Laufzeiten, sortiert nach Produkt und Version; ohne Fund kein Eintrag."""
        sql = _SELECT
        params: tuple[object, ...] = ()
        if system_id is not None:
            sql += " WHERE system_id = ?"
            params = (system_id,)
        found: dict[int, list[Runtime]] = {}
        with self._db.connect() as conn:
            for row in conn.execute(sql, params):
                found.setdefault(row["system_id"], []).append(_runtime_of(row))
        for items in found.values():
            items.sort(key=sort_key)
        return found

    def runtime_scans(self) -> dict[int, Scan]:
        """Je System, wann die Laufzeiten zuletzt gelesen wurden; ohne Eintrag: noch nie."""
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT system_id, scanned_at, containers FROM system_runtime_scans"
            ).fetchall()
        return {
            row["system_id"]: Scan(from_db_timestamp(row["scanned_at"]), _split(row["containers"]))
            for row in rows
        }
