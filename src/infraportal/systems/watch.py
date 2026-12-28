"""Server / Systeme: Überwachung je Dienst und je geplanter Aufgabe abwählen (seit 3.51.0).

Die Prüfungen „Dienst steht“ und „Aufgabe fehlgeschlagen“ gelten als Vorgabe für alles, was der
Server meldet. Hier steht, was davon ausgenommen ist: je Server der Name eines Dienstes oder der
Pfad einer Aufgabe. Eine Zeile heißt „nicht überwacht“, keine Zeile heißt „überwacht“. Das ist
die Vorgabe, auch für alles Bestehende.

Anders als die Ausnahmelisten der Verwaltung (Platzhalter, für alle Server) gilt ein Eintrag nur
für den einen Dienst oder die eine Aufgabe auf dem einen Server. ``checks.CheckService`` lässt
Ausgenommenes aus dem Ergebnis; damit fehlen sie auch in den Kennzahlen der Überwachung und
lösen keinen Alarm aus.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from ..db import Database, to_db_timestamp
from .models import Service

KIND_SERVICE = "service"
KIND_TASK = "task"
KINDS = (KIND_SERVICE, KIND_TASK)
KIND_TITLES = {KIND_SERVICE: "Dienst", KIND_TASK: "Aufgabe"}
MAX_NAME = 500


@dataclass(frozen=True)
class Unwatched:
    """Was an einem Server nicht überwacht wird."""

    services: frozenset[str] = field(default_factory=frozenset)
    tasks: frozenset[str] = field(default_factory=frozenset)
    """Pfade der Aufgaben, wie gemeldet."""


def watchable(service: Service) -> bool:
    """Dienste, die die Prüfung „Dienst steht“ überhaupt ansieht: Start „automatisch“ ohne
    Auslöser (oder unter Linux fehlgeschlagen), ohne Windows-eigene."""
    if service.is_windows:
        return False
    return (service.start_type == "Automatic" and not service.trigger_start) or (
        service.status == "Failed"
    )


class WatchStore:
    def __init__(self, database: Database) -> None:
        self._db = database

    def _read(self, system_id: int | None) -> dict[int, Unwatched]:
        sql = "SELECT system_id, kind, name FROM check_unwatched"
        params: tuple[object, ...] = ()
        if system_id is not None:
            sql += " WHERE system_id = ?"
            params = (system_id,)
        found: dict[int, dict[str, set[str]]] = {}
        with self._db.connect() as conn:
            for row in conn.execute(sql, params):
                kinds = found.setdefault(row["system_id"], {})
                kinds.setdefault(row["kind"], set()).add(row["name"])
        return {
            sid: Unwatched(
                frozenset(kinds.get(KIND_SERVICE, ())), frozenset(kinds.get(KIND_TASK, ()))
            )
            for sid, kinds in found.items()
        }

    def everything(self) -> dict[int, Unwatched]:
        return self._read(None)

    def for_system(self, system_id: int) -> Unwatched:
        return self._read(system_id).get(system_id, Unwatched())

    def set_watched(
        self, system_id: int, kind: str, name: str, watched: bool, *, by: str, now: datetime
    ) -> bool:
        """Überwachung ein- oder ausschalten; False, wenn es schon so war."""
        if kind not in KINDS:
            raise ValueError("Unbekannte Art.")
        if not name or len(name) > MAX_NAME:
            raise ValueError("Name fehlt oder ist zu lang.")
        key = (system_id, kind, name)
        with self._db.transaction() as conn:
            if watched:
                done = conn.execute(
                    "DELETE FROM check_unwatched WHERE system_id = ? AND kind = ? AND name = ?",
                    key,
                )
            else:
                done = conn.execute(
                    "INSERT OR IGNORE INTO check_unwatched (system_id, kind, name, set_at, set_by)"
                    " VALUES (?, ?, ?, ?, ?)",
                    (*key, to_db_timestamp(now), by),
                )
            return done.rowcount > 0


__all__ = [
    "KINDS",
    "KIND_SERVICE",
    "KIND_TASK",
    "KIND_TITLES",
    "MAX_NAME",
    "Unwatched",
    "WatchStore",
    "watchable",
]
