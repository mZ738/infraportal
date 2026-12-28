"""Server / Systeme: Befunde aus einem Ereignis als geklärt markieren (seit 3.63.0).

„Unerwarteter Neustart“ und „Geplante Aufgabe fehlgeschlagen“ melden etwas, das schon geschehen
ist. Beheben lässt sich daran nichts mehr: Der Neustart steht sieben Tage im Protokoll, die
Aufgabe bleibt fehlgeschlagen, bis sie wieder läuft. Eine Quittierung in der Überwachung ist
dafür das falsche Mittel: Sie gilt auf Zeit und verschweigt auch das nächste Ereignis.

Hier steht stattdessen je Server, **bis zu welchem Zeitpunkt** ein solcher Befund geklärt ist:
der Zeitpunkt des jüngsten Neustarts bzw. der letzten Ausführung der Aufgabe beim Markieren.
``checks.CheckService`` lässt alles bis dahin aus dem Ergebnis; ein späteres Ereignis zählt
wieder. Damit endet der Alarm und kommt nur bei einem neuen Ereignis zurück.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime

from ..db import Database, from_db_timestamp, to_db_timestamp

KIND_RESTART = "restart"
KIND_TASK = "task"
KINDS = (KIND_RESTART, KIND_TASK)
KIND_TITLES = {KIND_RESTART: "Unerwarteter Neustart", KIND_TASK: "Geplante Aufgabe"}
MAX_NAME = 500
MAX_REASON = 300


@dataclass(frozen=True)
class Mark:
    until: datetime
    """Ereignisse bis zu diesem Zeitpunkt gelten als geklärt."""
    by: str
    at: datetime
    reason: str = ""


@dataclass(frozen=True)
class Cleared:
    """Was an einem Server als geklärt markiert ist."""

    restart: Mark | None = None
    tasks: Mapping[str, Mark] = field(default_factory=dict)
    """Je Pfad einer Aufgabe, wie gemeldet."""

    def covers_restart(self, occurred_at: datetime) -> bool:
        return self.restart is not None and occurred_at <= self.restart.until

    def covers_task(self, path: str, last_run: datetime | None) -> bool:
        mark = self.tasks.get(path)
        return mark is not None and (last_run is None or last_run <= mark.until)


class ClearedStore:
    def __init__(self, database: Database) -> None:
        self._db = database

    def _read(self, system_id: int | None) -> dict[int, Cleared]:
        sql = (
            "SELECT system_id, kind, name, cleared_until, reason, set_at, set_by FROM check_cleared"
        )
        params: tuple[object, ...] = ()
        if system_id is not None:
            sql += " WHERE system_id = ?"
            params = (system_id,)
        restarts: dict[int, Mark] = {}
        tasks: dict[int, dict[str, Mark]] = {}
        with self._db.connect() as conn:
            for row in conn.execute(sql, params):
                mark = Mark(
                    from_db_timestamp(row["cleared_until"]),
                    row["set_by"],
                    from_db_timestamp(row["set_at"]),
                    row["reason"],
                )
                if row["kind"] == KIND_RESTART:
                    restarts[row["system_id"]] = mark
                else:
                    tasks.setdefault(row["system_id"], {})[row["name"]] = mark
        return {
            sid: Cleared(restarts.get(sid), tasks.get(sid, {}))
            for sid in restarts.keys() | tasks.keys()
        }

    def everything(self) -> dict[int, Cleared]:
        return self._read(None)

    def for_system(self, system_id: int) -> Cleared:
        return self._read(system_id).get(system_id, Cleared())

    def mark(
        self,
        system_id: int,
        kind: str,
        name: str,
        until: datetime,
        *,
        by: str,
        now: datetime,
        reason: str = "",
    ) -> None:
        """Als geklärt markieren bis ``until``; ein früherer Eintrag wird ersetzt."""
        if kind not in KINDS:
            raise ValueError("Unbekannte Art.")
        if (kind == KIND_TASK) != bool(name) or len(name) > MAX_NAME:
            raise ValueError("Name fehlt, ist zu lang oder gehört nicht zu dieser Art.")
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT INTO check_cleared (system_id, kind, name, cleared_until, reason, set_at,"
                " set_by) VALUES (?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT (system_id, kind, name) DO UPDATE SET"
                " cleared_until = excluded.cleared_until, reason = excluded.reason,"
                " set_at = excluded.set_at, set_by = excluded.set_by",
                (
                    system_id,
                    kind,
                    name,
                    to_db_timestamp(until),
                    reason[:MAX_REASON],
                    to_db_timestamp(now),
                    by,
                ),
            )

    def reopen(self, system_id: int, kind: str, name: str) -> bool:
        """Markierung aufheben; False, wenn es keine gab."""
        with self._db.transaction() as conn:
            done = conn.execute(
                "DELETE FROM check_cleared WHERE system_id = ? AND kind = ? AND name = ?",
                (system_id, kind, name),
            )
            return done.rowcount > 0


__all__ = [
    "KINDS",
    "KIND_RESTART",
    "KIND_TASK",
    "KIND_TITLES",
    "MAX_NAME",
    "MAX_REASON",
    "Cleared",
    "ClearedStore",
    "Mark",
]
