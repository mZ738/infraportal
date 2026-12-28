"""Laufzeitdaten der Systeme: Dienste, geplante Aufgaben, Neustarts, IIS-Bindungen."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime

from ...db import from_db_timestamp, to_db_timestamp
from ..models import IisBinding, RestartEvent, ScheduledTask, Service, TaskRun
from ._base import RepositoryBase


def _runs_from_db(text: str | None) -> tuple[TaskRun, ...] | None:
    if text is None:
        return None
    return tuple(TaskRun(from_db_timestamp(at), int(result)) for at, result in json.loads(text))


def _service_of(r: sqlite3.Row) -> Service:
    return Service(
        r["name"],
        r["display_name"],
        r["status"],
        r["start_type"],
        r["account"],
        r["image_path"],
        bool(r["trigger_start"]),
    )


def _task_of(r: sqlite3.Row) -> ScheduledTask:
    return ScheduledTask(
        path=r["path"],
        enabled=bool(r["enabled"]),
        state=r["state"],
        last_run=from_db_timestamp(r["last_run"]) if r["last_run"] else None,
        last_result=r["last_result"],
        next_run=from_db_timestamp(r["next_run"]) if r["next_run"] else None,
        missed_runs=r["missed_runs"],
        account=r["account"],
        runs=_runs_from_db(r["runs"]),
    )


class RuntimeMixin(RepositoryBase):
    """Bereich von ``SystemRepository``: Dienste, Aufgaben, Neustarts, IIS."""

    def services(self, system_id: int) -> list[Service]:
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT name, display_name, status, start_type, account, image_path, trigger_start"
                " FROM system_services WHERE system_id = ? ORDER BY name COLLATE NOCASE",
                (system_id,),
            ).fetchall()
        return [_service_of(r) for r in rows]

    def mark_service_running(self, system_id: int, name: str) -> None:
        """Ein Dienst wurde aus dem Portal gestartet und läuft (seit 3.51.0).

        Sonst stünde er bis zur nächsten Abfrage weiter unter „Dienste, die stehen“."""
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE system_services SET status = 'Running' WHERE system_id = ? AND name = ?",
                (system_id, name),
            )

    def stopped_automatic_services(self, system_id: int | None = None) -> dict[int, list[Service]]:
        """Dienste mit Start „automatisch“, die bei der letzten Meldung standen (seit 2.15.0)."""
        where = " AND system_id = ?" if system_id is not None else ""
        params = (*(() if system_id is None else (system_id,)),)
        # where ist einer von zwei festen Texten, nie eine Eingabe.
        sql = (
            "SELECT system_id, name, display_name, status, start_type, account, image_path,"  # noqa: S608
            " trigger_start FROM system_services WHERE ((start_type = 'Automatic'"
            f" AND status = 'Stopped') OR status = 'Failed'){where}"
            " ORDER BY system_id, name COLLATE NOCASE"
        )
        found: dict[int, list[Service]] = {}
        with self._db.connect() as conn:
            for r in conn.execute(sql, params):
                found.setdefault(r["system_id"], []).append(_service_of(r))
        return found

    def tasks(self, system_id: int | None = None) -> dict[int, list[ScheduledTask]]:
        """Geplante Aufgaben je System, nach Pfad (seit 2.15.0)."""
        where = " WHERE system_id = ?" if system_id is not None else ""
        params = (*(() if system_id is None else (system_id,)),)
        sql = f"SELECT * FROM system_tasks{where} ORDER BY system_id, path COLLATE NOCASE"  # noqa: S608
        found: dict[int, list[ScheduledTask]] = {}
        with self._db.connect() as conn:
            for r in conn.execute(sql, params):
                found.setdefault(r["system_id"], []).append(_task_of(r))
        return found

    def restart_events(
        self, since: datetime | None = None, system_id: int | None = None
    ) -> dict[int, list[RestartEvent]]:
        """Unerwartete Neustarts je System, jüngste zuerst (seit 2.15.0)."""
        clauses: list[str] = []
        params: list[object] = []
        if since is not None:
            clauses.append("occurred_at >= ?")
            params.append(to_db_timestamp(since))
        if system_id is not None:
            clauses.append("system_id = ?")
            params.append(system_id)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        # where besteht nur aus den festen Texten oben.
        sql = (
            "SELECT system_id, occurred_at, event_id, source FROM system_events"  # noqa: S608
            f"{where} ORDER BY system_id, occurred_at DESC"
        )
        found: dict[int, list[RestartEvent]] = {}
        with self._db.connect() as conn:
            for r in conn.execute(sql, params):
                found.setdefault(r["system_id"], []).append(
                    RestartEvent(from_db_timestamp(r["occurred_at"]), r["event_id"], r["source"])
                )
        return found

    def iis_bindings(self, system_id: int | None = None) -> dict[int, list[IisBinding]]:
        """Bindungen der IIS-Sites je System, in gemeldeter Reihenfolge (seit 2.15.0)."""
        where = " WHERE system_id = ?" if system_id is not None else ""
        params = (*(() if system_id is None else (system_id,)),)
        sql = f"SELECT * FROM system_iis_bindings{where} ORDER BY system_id, position"  # noqa: S608
        found: dict[int, list[IisBinding]] = {}
        with self._db.connect() as conn:
            for r in conn.execute(sql, params):
                found.setdefault(r["system_id"], []).append(
                    IisBinding(
                        r["site"],
                        r["site_state"],
                        r["protocol"],
                        r["binding"],
                        r["host"],
                        r["thumbprint"],
                        r["store"],
                    )
                )
        return found
