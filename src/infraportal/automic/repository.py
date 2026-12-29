"""Speicher der Anwendung „Automic“ (seit 3.40.0): Läufe je run_id und die Abrufe."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime

from ..clearmark import ClearMark
from ..db import Database, from_db_timestamp, to_db_timestamp, utc_now
from .client import RawRun

KEEP_FETCHES = 300
"""So viele Abrufe bleiben stehen: bei einem Abruf alle 5 Minuten gut ein Tag."""
MAX_DESCRIPTION = 300
"""Beschreibung eines startbaren Objekts (seit 3.58.0)."""


@dataclass(frozen=True)
class Run:
    run_id: int
    name: str
    type: str
    status: int
    status_text: str
    activation_time: datetime
    start_time: datetime | None
    end_time: datetime | None
    runtime: int
    estimated_runtime: int
    agent: str
    queue: str
    user: str
    start_type: str
    return_code: int
    parent: int


@dataclass(frozen=True)
class Fetch:
    id: int
    started_at: datetime
    finished_at: datetime
    ok: bool
    auth_failed: bool
    kind: str
    rows: int
    message: str


def _moment(value: str | None) -> datetime | None:
    return from_db_timestamp(value) if value else None


def _stamp(value: datetime | None) -> str | None:
    return to_db_timestamp(value) if value is not None else None


def _run(row: sqlite3.Row) -> Run:
    return Run(
        run_id=row["run_id"],
        name=row["name"],
        type=row["type"],
        status=row["status"],
        status_text=row["status_text"],
        activation_time=from_db_timestamp(row["activation_time"]),
        start_time=_moment(row["start_time"]),
        end_time=_moment(row["end_time"]),
        runtime=row["runtime"],
        estimated_runtime=row["estimated_runtime"],
        agent=row["agent"],
        queue=row["queue"],
        user=row["run_user"],
        start_type=row["start_type"],
        return_code=row["return_code"],
        parent=row["parent"],
    )


_COLUMNS = (
    "run_id, name, type, status, status_text, activation_time, start_time, end_time, runtime,"
    " estimated_runtime, agent, queue, run_user, start_type, return_code, parent"
)


def read_runs(conn: sqlite3.Connection, where: str, params: Sequence[object]) -> list[Run]:
    """Läufe in einer offenen Transaktion, älteste zuerst; ``where`` ist fester Text."""
    rows = conn.execute(
        f"SELECT {_COLUMNS} FROM automic_runs WHERE {where} ORDER BY activation_time, run_id",  # noqa: S608 - feste Spalten und Platzhalter
        params,
    ).fetchall()
    return [_run(row) for row in rows]


class AutomicRepository:
    def __init__(self, database: Database) -> None:
        self._db = database

    @property
    def database(self) -> Database:
        return self._db

    # -- Schreiben --

    def store(self, runs: Iterable[RawRun], *, now: datetime | None = None) -> int:
        """Legt Läufe an oder bringt sie auf den Stand der Antwort; Zahl der Zeilen."""
        stamp = to_db_timestamp(now or utc_now())
        count = 0
        with self._db.transaction() as conn:
            deleted = {
                row["name"]: row["deleted_until"]
                for row in conn.execute("SELECT name, deleted_until FROM automic_deleted")
            }
            for run in runs:
                activated = to_db_timestamp(run.activation_time)
                if activated <= deleted.get(run.name, ""):
                    # Gelöschter Job (jobs.py): Der Lauf bleibt weg, zählt aber für die Stille.
                    conn.execute(
                        "UPDATE automic_deleted SET last_activation = MAX(last_activation, ?)"
                        " WHERE name = ?",
                        (activated, run.name),
                    )
                    continue
                conn.execute(
                    f"INSERT INTO automic_runs ({_COLUMNS}, updated_at)"  # noqa: S608 - feste Spalten und Platzhalter
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
                    " ON CONFLICT(run_id) DO UPDATE SET name = excluded.name,"
                    " type = excluded.type, status = excluded.status,"
                    " status_text = excluded.status_text,"
                    " activation_time = excluded.activation_time,"
                    " start_time = excluded.start_time, end_time = excluded.end_time,"
                    " runtime = excluded.runtime, estimated_runtime = excluded.estimated_runtime,"
                    " agent = excluded.agent, queue = excluded.queue,"
                    " run_user = excluded.run_user, start_type = excluded.start_type,"
                    " return_code = excluded.return_code, parent = excluded.parent,"
                    " updated_at = excluded.updated_at",
                    (
                        run.run_id,
                        run.name,
                        run.type,
                        run.status,
                        run.status_text,
                        activated,
                        _stamp(run.start_time),
                        _stamp(run.end_time),
                        run.runtime,
                        run.estimated_runtime,
                        run.agent,
                        run.queue,
                        run.user,
                        run.start_type,
                        run.return_code,
                        run.parent,
                        stamp,
                    ),
                )
                count += 1
        return count

    def purge(self, before: datetime) -> int:
        with self._db.transaction() as conn:
            cursor = conn.execute(
                "DELETE FROM automic_runs WHERE activation_time < ?", (to_db_timestamp(before),)
            )
            conn.execute(
                "DELETE FROM automic_deleted WHERE deleted_until < ?", (to_db_timestamp(before),)
            )
        return cursor.rowcount

    def record_fetch(
        self,
        started_at: datetime,
        *,
        ok: bool,
        kind: str,
        rows: int = 0,
        auth_failed: bool = False,
        message: str = "",
    ) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT INTO automic_fetches (started_at, finished_at, ok, auth_failed, kind,"
                " rows, message) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    to_db_timestamp(started_at),
                    to_db_timestamp(utc_now()),
                    int(ok),
                    int(auth_failed),
                    kind,
                    rows,
                    message[:300],
                ),
            )
            conn.execute(
                "DELETE FROM automic_fetches WHERE id NOT IN"  # noqa: S608 - feste Spalten und Platzhalter
                f" (SELECT id FROM automic_fetches ORDER BY id DESC LIMIT {KEEP_FETCHES})"
            )

    # -- Lesen --

    def fetches(self, limit: int = 50) -> list[Fetch]:
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM automic_fetches ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [
            Fetch(
                id=row["id"],
                started_at=from_db_timestamp(row["started_at"]),
                finished_at=from_db_timestamp(row["finished_at"]),
                ok=bool(row["ok"]),
                auth_failed=bool(row["auth_failed"]),
                kind=row["kind"],
                rows=row["rows"],
                message=row["message"],
            )
            for row in rows
        ]

    def last_success(self) -> Fetch | None:
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT id FROM automic_fetches WHERE ok = 1 ORDER BY id DESC LIMIT 1"
            ).fetchone()
        if row is None:
            return None
        return next((f for f in self.fetches(KEEP_FETCHES) if f.id == row["id"]), None)

    def failures_in_a_row(self) -> tuple[int, bool]:
        """(gescheiterte Abrufe seit dem letzten gelungenen, letzter davon an der Anmeldung)."""
        count = 0
        auth = False
        for fetch in self.fetches(KEEP_FETCHES):
            if fetch.ok:
                break
            if count == 0:
                auth = fetch.auth_failed
            count += 1
        return count, auth

    def runs_since(self, since: datetime, *, types: Sequence[str] | None = None) -> list[Run]:
        """Läufe, aktiviert seit ``since``, neueste zuerst."""
        query = f"SELECT {_COLUMNS} FROM automic_runs WHERE activation_time >= ?"  # noqa: S608 - feste Spalten und Platzhalter
        params: list[object] = [to_db_timestamp(since)]
        if types:
            query += f" AND type IN ({', '.join('?' for _ in types)})"
            params.extend(types)
        query += " ORDER BY activation_time DESC, run_id DESC"
        with self._db.connect() as conn:
            return [_run(row) for row in conn.execute(query, params).fetchall()]

    def run(self, run_id: int) -> Run | None:
        """Ein gelesener Lauf (seit 3.50.0, Seite des Laufs)."""
        with self._db.connect() as conn:
            row = conn.execute(
                f"SELECT {_COLUMNS} FROM automic_runs WHERE run_id = ?",  # noqa: S608 - feste Spalten und Platzhalter
                (run_id,),
            ).fetchone()
        return _run(row) if row is not None else None

    def runs_of(self, name: str, limit: int, statuses: Iterable[int] = ()) -> list[Run]:
        """Die jüngsten Läufe eines Objekts, neueste zuerst; mit ``statuses`` nur diese."""
        wanted = sorted(statuses)
        only = f" AND status IN ({', '.join('?' for _ in wanted)})" if wanted else ""
        with self._db.connect() as conn:
            rows = conn.execute(
                f"SELECT {_COLUMNS} FROM automic_runs WHERE name = ?{only}"  # noqa: S608 - feste Spalten und Platzhalter
                " ORDER BY activation_time DESC, run_id DESC LIMIT ?",
                [name, *wanted, limit],
            ).fetchall()
        return [_run(row) for row in rows]

    def open_runs(self) -> list[Run]:
        with self._db.connect() as conn:
            rows = conn.execute(
                f"SELECT {_COLUMNS} FROM automic_runs WHERE end_time IS NULL"  # noqa: S608 - feste Spalten und Platzhalter
                " ORDER BY activation_time"
            ).fetchall()
        return [_run(row) for row in rows]

    def ended_since(self, since: datetime) -> list[Run]:
        with self._db.connect() as conn:
            rows = conn.execute(
                f"SELECT {_COLUMNS} FROM automic_runs WHERE end_time >= ?"  # noqa: S608 - feste Spalten und Platzhalter
                " ORDER BY end_time DESC, run_id DESC",
                (to_db_timestamp(since),),
            ).fetchall()
        return [_run(row) for row in rows]

    def last_activation(self) -> datetime | None:
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT MAX(moment) AS m FROM (SELECT MAX(activation_time) AS moment"
                " FROM automic_runs UNION ALL SELECT MAX(last_activation) FROM automic_deleted)"
            ).fetchone()
        return _moment(row["m"]) if row else None

    def last_ok(self, names: Iterable[str]) -> dict[str, datetime]:
        """Letzter gelungene Lauf (1900) je Name, nach Aktivierung."""
        wanted = sorted(set(names))
        if not wanted:
            return {}
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT name, MAX(activation_time) AS m FROM automic_runs WHERE status = 1900"  # noqa: S608 - feste Spalten und Platzhalter
                f" AND name IN ({', '.join('?' for _ in wanted)}) GROUP BY name",
                wanted,
            ).fetchall()
        return {row["name"]: from_db_timestamp(row["m"]) for row in rows}

    def activations(self, types: Sequence[str]) -> dict[tuple[str, str], list[datetime]]:
        """Aktivierungen je (Name, Typ), aufsteigend: Grundlage des gelernten Takts."""
        found: dict[tuple[str, str], list[datetime]] = {}
        if not types:
            return found
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT name, type, activation_time FROM automic_runs"  # noqa: S608 - feste Spalten und Platzhalter
                f" WHERE type IN ({', '.join('?' for _ in types)})"
                " ORDER BY name, activation_time",
                list(types),
            ).fetchall()
        for row in rows:
            found.setdefault((row["name"], row["type"]), []).append(
                from_db_timestamp(row["activation_time"])
            )
        return found

    def last_agents(self, names: Iterable[str]) -> dict[str, str]:
        """Seit 4.13.0: Agent des zuletzt aktivierten Laufs je Name; Objekte ohne Lauf fehlen."""
        wanted = sorted(set(names))
        if not wanted:
            return {}
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT name, agent FROM automic_runs"  # noqa: S608 - feste Spalten und Platzhalter
                f" WHERE name IN ({', '.join('?' for _ in wanted)})"
                " ORDER BY activation_time, run_id",
                wanted,
            ).fetchall()
        return {row["name"]: row["agent"] for row in rows}

    def recent_ok(self, limit: int, names: Iterable[str] | None = None) -> dict[str, list[Run]]:
        """Seit 3.67.0: die jüngsten ``limit`` gelungenen Läufe (1900) je Objekt, neueste zuerst;
        Grundlage der Laufzeitstatistik. Mit ``names`` nur diese Objekte."""
        wanted = sorted(set(names)) if names is not None else None
        if wanted == []:
            return {}
        where = f" AND name IN ({', '.join('?' for _ in wanted)})" if wanted else ""
        with self._db.connect() as conn:
            rows = conn.execute(
                f"SELECT {_COLUMNS} FROM (SELECT *, ROW_NUMBER() OVER (PARTITION BY name"  # noqa: S608 - feste Spalten und Platzhalter
                " ORDER BY activation_time DESC, run_id DESC) AS position FROM automic_runs"
                f" WHERE status = 1900 AND end_time IS NOT NULL{where})"
                " WHERE position <= ? ORDER BY name, position",
                [*(wanted or []), limit],
            ).fetchall()
        found: dict[str, list[Run]] = {}
        for row in rows:
            found.setdefault(row["name"], []).append(_run(row))
        return found

    def count(self) -> int:
        with self._db.connect() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM automic_runs").fetchone()[0])

    # -- Als geklärt markiert (seit 3.63.0) --

    def cleared(self) -> dict[str, ClearMark]:
        """Objektname → bis wann seine Fehlläufe geklärt sind."""
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT name, cleared_until, reason, set_at, set_by FROM automic_cleared"
            ).fetchall()
        return {
            row["name"]: ClearMark(
                from_db_timestamp(row["cleared_until"]),
                row["set_by"],
                from_db_timestamp(row["set_at"]),
                row["reason"],
            )
            for row in rows
        }

    def mark_cleared(
        self, name: str, until: datetime, *, by: str, now: datetime, reason: str = ""
    ) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT INTO automic_cleared (name, cleared_until, reason, set_at, set_by)"
                " VALUES (?, ?, ?, ?, ?) ON CONFLICT(name) DO UPDATE SET"
                " cleared_until = excluded.cleared_until, reason = excluded.reason,"
                " set_at = excluded.set_at, set_by = excluded.set_by",
                (name, to_db_timestamp(until), reason, to_db_timestamp(now), by),
            )

    def reopen(self, name: str) -> bool:
        with self._db.transaction() as conn:
            return conn.execute("DELETE FROM automic_cleared WHERE name = ?", (name,)).rowcount > 0

    # -- Beschreibungen startbarer Objekte (seit 3.58.0) --

    def start_descriptions(self) -> dict[str, str]:
        """Objektname (Großbuchstaben) → Beschreibung; Objekte ohne fehlen."""
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT name, description FROM automic_start_descriptions"
            ).fetchall()
        return {row["name"]: row["description"] for row in rows}

    def set_start_description(self, name: str, text: str, username: str) -> None:
        """Setzt die Beschreibung; leer löscht sie. Ob das Objekt in der Freigabeliste steht,
        prüft der Aufrufer."""
        text = " ".join(text.split())
        if len(text) > MAX_DESCRIPTION or not text.isprintable():
            raise ValueError(f"Die Beschreibung hat höchstens {MAX_DESCRIPTION} Zeichen.")
        with self._db.transaction() as conn:
            if not text:
                conn.execute("DELETE FROM automic_start_descriptions WHERE name = ?", (name,))
                return
            conn.execute(
                "INSERT INTO automic_start_descriptions (name, description, updated_by,"
                " updated_at) VALUES (?, ?, ?, ?) ON CONFLICT(name) DO UPDATE SET"
                " description = excluded.description, updated_by = excluded.updated_by,"
                " updated_at = excluded.updated_at",
                (name, text, username, to_db_timestamp(utc_now())),
            )
