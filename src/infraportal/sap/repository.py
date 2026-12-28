"""SAP: Speicher für SAP-Systeme, ihre HANA-Datenbanken und die Berichte (seit 3.13.0).

Jeder Bericht ersetzt den Stand der gemeldeten Datenbanken. Die Bewertung (in Ordnung, Warnung,
Fehler, veraltet) rechnet das Portal aus den gespeicherten Werten, nicht das Skript.

Hier steht nur der Datenzugriff (``SapRepository``); die
Modelle stehen in ``models.py``, die Bewertung einer Datenbank in ``evaluate.py``.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta, tzinfo

from ..db import Database, from_db_timestamp, to_db_timestamp, utc_now
from ..teams import TeamRule, team_for
from . import disks as disk_states
from .config import SapSettings
from .evaluate import SapDatabase
from .models import (
    Alert,
    Backup,
    DayCheck,
    JobDay,
    JobFailure,
    License,
    Replica,
    ReportRow,
    SapSystem,
    Service,
    _number,
    _true,
    _utc,
    sap_time,
    worst,
)
from .report import (
    EXTRA_QUERIES,
    Q_ALERTS,
    Q_BACKUP_SUCCESS,
    Q_BACKUPS,
    Q_BLOCKED,
    Q_CHECKERS,
    Q_DATABASES,
    Q_DISKS,
    Q_IDENTITY,
    Q_JOB_FAILURES,
    Q_JOBS,
    Q_LICENSE,
    Q_LOCKS,
    Q_REPLICATION,
    Q_REPLICATION_DETAILS,
    Q_SERVICES,
    DatabaseReport,
    Report,
)

KEEP_REPORTS = 500
KEEP_DAYS = 90
"""Tagescheck: so viele Tage bleiben gespeichert (seit 3.45.0)."""
MAX_DAY_PROBLEMS = 50
MAX_DESCRIPTION = 200
MAX_ENVIRONMENT = 40
KEEP_JOB_DAYS = 90


def _stamp(value: datetime | None) -> str | None:
    return to_db_timestamp(value) if value else None


def _when(value: str | None) -> datetime | None:
    return from_db_timestamp(value) if value else None


_LISTS = {
    Q_SERVICES: "services",
    Q_LICENSE: "license",
    Q_REPLICATION_DETAILS: "replication_details",
    Q_CHECKERS: "checkers",
}
"""Abfragen, deren Zeilen unverändert als Liste gespeichert werden, und ihre Spalte."""


class SapRepository:
    def __init__(self, database: Database, *, zone: tzinfo = UTC) -> None:
        self._database = database
        self._zone = zone
        """Zeitzone des Portals: Verlauf der Jobs und Tagescheck zählen je Tag dort. Bis 4.11.0
        je Tag in UTC; früher gespeicherte Tage bleiben, wie sie sind."""

    def job_day(self, now: datetime) -> date:
        """Der Tag, unter dem Verlauf der Jobs und Tagescheck einen Bericht von ``now`` führen."""
        return now.astimezone(self._zone).date()

    @property
    def database(self) -> Database:
        return self._database

    # --- Schreiben ---------------------------------------------------------------------------

    def store(
        self,
        report: Report,
        now: datetime | None = None,
        team_rules: Sequence[TeamRule] = (),
    ) -> int:
        """Übernimmt einen Bericht; gibt die Zahl der Datenbanken zurück.

        Ein neues System bekommt sein Sachgebiet aus der ersten passenden Zuordnungsregel
        (seit 3.45.0); ein bestehendes behält seines.
        """
        now = now or utc_now()
        stamp = to_db_timestamp(now)
        with self._database.transaction() as connection:
            for item in report.databases:
                connection.execute(
                    "INSERT OR IGNORE INTO sap_systems (sid, created_at, team) VALUES (?, ?, ?)",
                    (item.sid, stamp, team_for(team_rules, item.sid)),
                )
                system_id = connection.execute(
                    "SELECT id FROM sap_systems WHERE sid = ?", (item.sid,)
                ).fetchone()[0]
                self._store_database(connection, system_id, item, report.collector, now)
            connection.execute(
                "INSERT INTO sap_reports (received_at, collector, script_version, databases,"
                " unreachable, query_errors) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    stamp,
                    report.collector,
                    report.script_version,
                    len(report.databases),
                    sum(not item.reachable for item in report.databases),
                    sum(len(item.errors) for item in report.databases if item.reachable),
                ),
            )
            connection.execute(
                "DELETE FROM sap_reports WHERE id NOT IN"
                " (SELECT id FROM sap_reports ORDER BY id DESC LIMIT ?)",
                (KEEP_REPORTS,),
            )
        return len(report.databases)

    def _store_database(
        self, connection, system_id: int, item: DatabaseReport, collector: str, now: datetime
    ) -> None:
        stamp = to_db_timestamp(now)
        errors = json.dumps(item.errors, ensure_ascii=False, sort_keys=True)
        row = connection.execute(
            "SELECT id FROM sap_databases WHERE system_id = ? AND label = ?",
            (system_id, item.label),
        ).fetchone()
        if row is None:
            database_id = connection.execute(
                "INSERT INTO sap_databases (system_id, kind, label, collector, method,"
                " reported_at, reachable, errors) VALUES (?, ?, ?, ?, ?, ?, 0, ?)",
                (system_id, item.kind, item.label, collector, item.method, stamp, errors),
            ).lastrowid
        else:
            database_id = row[0]
        if not item.reachable:
            # Name, Host und Version bleiben stehen; was den Zustand beschreibt, gilt nicht mehr.
            connection.execute(
                "UPDATE sap_databases SET kind = ?, collector = ?, method = ?, reported_at = ?,"
                " reachable = 0, active = '', replication = '', blocked = NULL, locks = NULL,"
                " services = '[]', errors = ? WHERE id = ?",
                (item.kind, collector, item.method, stamp, errors, database_id),
            )
            return
        _sid, db_name, host, version, uptime = item.rows[Q_IDENTITY][0]
        seconds = _number(uptime)
        started = now - timedelta(seconds=seconds) if seconds is not None and seconds >= 0 else None
        tenants = [list(row) for row in item.rows.get(Q_DATABASES, ())]
        names = {name.casefold(): state for name, state in tenants}
        active = names.get(db_name.casefold(), "")
        if not active and len(names) == 1:
            active = next(iter(names.values()))
        replication = [
            [state, _number(count) or 0] for state, count in item.rows.get(Q_REPLICATION, ())
        ]

        def count(query: str) -> int | None:
            rows = item.rows.get(query)
            return _number(rows[0][0]) if rows else None

        connection.execute(
            "UPDATE sap_databases SET kind = ?, collector = ?, method = ?, reported_at = ?,"
            " reachable = 1, reached_at = ?, db_name = ?, host = ?, version = ?, started_at = ?,"
            " active = ?, replication = ?, blocked = ?, locks = ?, tenants = ?, errors = ?"
            " WHERE id = ?",
            (
                item.kind,
                collector,
                item.method,
                stamp,
                stamp,
                db_name[:128],
                host[:253].lower(),
                version[:64],
                _stamp(started),
                active[:32],
                json.dumps(replication),
                count(Q_BLOCKED),
                count(Q_LOCKS),
                json.dumps(tenants, ensure_ascii=False),
                errors,
                database_id,
            ),
        )
        # Scheitert oder fehlt eine Abfrage, bleibt ihr letzter Stand stehen; die Seite zeigt
        # den Fehler.
        for query, column in _LISTS.items():
            if query in item.rows:
                connection.execute(
                    f"UPDATE sap_databases SET {column} = ? WHERE id = ?",  # noqa: S608 - fest
                    (
                        json.dumps([list(row) for row in item.rows[query]], ensure_ascii=False),
                        database_id,
                    ),
                )
        if Q_BACKUPS in item.rows or Q_BACKUP_SUCCESS in item.rows:
            self._store_backups(connection, database_id, item)
        self._store_extra(connection, system_id, database_id, item, now, self.job_day(now))
        if Q_ALERTS in item.rows:
            connection.execute("DELETE FROM sap_db_alerts WHERE database_id = ?", (database_id,))
            connection.executemany(
                "INSERT INTO sap_db_alerts (database_id, alert_time, host, name, details,"
                " rating, action) VALUES (?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        database_id,
                        when[:19],
                        host[:253],
                        name[:300],
                        details,
                        _number(rating) or 0,
                        action,
                    )
                    for when, host, name, details, rating, action in item.rows[Q_ALERTS]
                ],
            )

    @staticmethod
    def _store_extra(
        connection,
        system_id: int,
        database_id: int,
        item: DatabaseReport,
        now: datetime,
        today: date,
    ) -> None:
        """Abfragen seit Skript-Version 2: neue Ergebnisse ersetzen die alten je Abfrage.

        Fehlt eine Abfrage oder scheitert sie, bleibt ihr letzter Stand stehen (wie bei den
        übrigen Listen); die Seite zeigt den Fehler. Dazu Verlauf der Jobs (90 Tage).
        """
        new = {query: item.rows[query] for query in EXTRA_QUERIES if query in item.rows}
        if not new:
            return
        if Q_DISKS in new:
            disk_states.store(connection, database_id, new[Q_DISKS], now)
        row = connection.execute(
            "SELECT extra FROM sap_databases WHERE id = ?", (database_id,)
        ).fetchone()
        extra = json.loads(row["extra"] or "{}")
        extra.update({query: [list(line) for line in rows] for query, rows in new.items()})
        connection.execute(
            "UPDATE sap_databases SET extra = ? WHERE id = ?",
            (json.dumps(extra, ensure_ascii=False, sort_keys=True), database_id),
        )
        stamp = to_db_timestamp(now)
        day = today.isoformat()
        if Q_JOBS in new:
            connection.execute(
                "DELETE FROM sap_jobs_daily WHERE system_id = ? AND day = ?", (system_id, day)
            )
            totals: dict[tuple[str, str], int] = {}
            for client, status, count in new[Q_JOBS]:
                key = (client[:3], status[:1])
                totals[key] = totals.get(key, 0) + (_number(count) or 0)
            connection.executemany(
                "INSERT INTO sap_jobs_daily (system_id, day, client, status, count)"
                " VALUES (?, ?, ?, ?, ?)",
                [(system_id, day, c, s, n) for (c, s), n in sorted(totals.items())],
            )
        if Q_JOB_FAILURES in new:
            connection.executemany(
                "INSERT OR IGNORE INTO sap_job_failures (system_id, client, job_name, job_count,"
                " ended, job_user, seen_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                [
                    (system_id, client[:3], name[:32], count[:8], ended[:14], user[:12], stamp)
                    for client, name, count, ended, user in new[Q_JOB_FAILURES]
                ],
            )
        keep = now - timedelta(days=KEEP_JOB_DAYS)
        first_kept = (today - timedelta(days=KEEP_JOB_DAYS)).isoformat()
        connection.execute("DELETE FROM sap_jobs_daily WHERE day < ?", (first_kept,))
        connection.execute(
            "DELETE FROM sap_job_failures WHERE seen_at < ?", (to_db_timestamp(keep),)
        )

    @staticmethod
    def _store_backups(connection, database_id: int, item: DatabaseReport) -> None:
        old = {
            row["entry_type"]: (row["started_at"], row["state"], row["last_success_at"])
            for row in connection.execute(
                "SELECT * FROM sap_db_backups WHERE database_id = ?", (database_id,)
            ).fetchall()
        }
        last = (
            {
                entry[:100]: (_stamp(_utc(started)), state[:40])
                for entry, started, state in item.rows[Q_BACKUPS]
            }
            if Q_BACKUPS in item.rows
            else {entry: (started, state) for entry, (started, state, _ok) in old.items() if state}
        )
        success = (
            {entry[:100]: _stamp(_utc(ended)) for entry, ended in item.rows[Q_BACKUP_SUCCESS]}
            if Q_BACKUP_SUCCESS in item.rows
            else {entry: ok for entry, (_started, _state, ok) in old.items() if ok}
        )
        connection.execute("DELETE FROM sap_db_backups WHERE database_id = ?", (database_id,))
        connection.executemany(
            "INSERT INTO sap_db_backups (database_id, entry_type, started_at, state,"
            " last_success_at) VALUES (?, ?, ?, ?, ?)",
            [
                (database_id, entry, *last.get(entry, (None, "")), success.get(entry))
                for entry in sorted(set(last) | set(success))
            ],
        )

    def update_system(self, sid: str, description: str, environment: str, team: str) -> bool:
        with self._database.transaction() as connection:
            done = connection.execute(
                "UPDATE sap_systems SET description = ?, environment = ?, team = ? WHERE sid = ?",
                (description[:MAX_DESCRIPTION], environment[:MAX_ENVIRONMENT], team, sid),
            )
            return done.rowcount > 0

    def apply_team_rules(self, rules: Sequence[TeamRule]) -> int:
        """Setzt an Systemen ohne Sachgebiet das der ersten passenden Regel; nie über ein
        gesetztes hinweg. Liefert die Zahl der zugeordneten Systeme."""
        with self._database.transaction() as connection:
            rows = connection.execute("SELECT id, sid FROM sap_systems WHERE team = ''").fetchall()
            changed = 0
            for row in rows:
                team = team_for(rules, row["sid"])
                if team:
                    connection.execute(
                        "UPDATE sap_systems SET team = ? WHERE id = ?", (team, row["id"])
                    )
                    changed += 1
        return changed

    def delete_system(self, sid: str) -> bool:
        """Entfernt das System mit Datenbanken, Backups und Meldungen. Meldet das Skript es
        weiter, legt der nächste Bericht es neu an."""
        with self._database.transaction() as connection:
            return connection.execute("DELETE FROM sap_systems WHERE sid = ?", (sid,)).rowcount > 0

    # --- Lesen -------------------------------------------------------------------------------

    def systems(self, sid: str | None = None, *, now: datetime | None = None) -> list[SapSystem]:
        with self._database.read_snapshot() as connection:
            where, args = (" WHERE sid = ?", (sid,)) if sid else ("", ())
            system_rows = connection.execute(
                f"SELECT * FROM sap_systems{where} ORDER BY sid",  # noqa: S608 - fester Text
                args,
            ).fetchall()
            ids = [row["id"] for row in system_rows]
            if not ids:
                return []
            marks = ",".join("?" * len(ids))
            database_rows = connection.execute(
                f"SELECT * FROM sap_databases WHERE system_id IN ({marks})"  # noqa: S608
                " ORDER BY kind, label",
                ids,
            ).fetchall()
            backups: dict[int, list[Backup]] = {}
            for row in connection.execute(
                "SELECT * FROM sap_db_backups ORDER BY entry_type"
            ).fetchall():
                backups.setdefault(row["database_id"], []).append(
                    Backup(
                        row["entry_type"],
                        _when(row["started_at"]),
                        row["state"],
                        _when(row["last_success_at"]),
                    )
                )
            alerts: dict[int, list[Alert]] = {}
            for row in connection.execute(
                "SELECT * FROM sap_db_alerts ORDER BY rating DESC, alert_time DESC"
            ).fetchall():
                alerts.setdefault(row["database_id"], []).append(
                    Alert(
                        row["alert_time"],
                        row["host"],
                        row["name"],
                        row["details"],
                        row["rating"],
                        row["action"],
                    )
                )
            now = now or utc_now()
            samples = disk_states.load(connection, now - timedelta(days=disk_states.WINDOW_DAYS))
        by_system: dict[int, list[SapDatabase]] = {}
        for row in database_rows:
            database = self._database_from(row, backups, alerts)
            if Q_DISKS in database.extra:
                database = replace(
                    database,
                    disks=disk_states.states(
                        database.extra[Q_DISKS], samples.get(database.id, {}), now
                    ),
                )
            by_system.setdefault(row["system_id"], []).append(database)
        return [
            SapSystem(
                id=row["id"],
                sid=row["sid"],
                description=row["description"],
                environment=row["environment"],
                created_at=from_db_timestamp(row["created_at"]),
                databases=tuple(by_system.get(row["id"], ())),
                team=row["team"],
            )
            for row in system_rows
        ]

    @staticmethod
    def _database_from(row, backups: dict, alerts: dict) -> SapDatabase:
        def rows(column: str) -> list[list[str]]:
            return json.loads(row[column] or "[]")

        return SapDatabase(
            id=row["id"],
            kind=row["kind"],
            label=row["label"],
            collector=row["collector"],
            method=row["method"],
            reported_at=from_db_timestamp(row["reported_at"]),
            reachable=bool(row["reachable"]),
            reached_at=_when(row["reached_at"]),
            db_name=row["db_name"],
            host=row["host"],
            version=row["version"],
            started_at=_when(row["started_at"]),
            active=row["active"],
            replication=tuple((str(state), int(count)) for state, count in rows("replication")),
            blocked=row["blocked"],
            locks=row["locks"],
            errors=json.loads(row["errors"]),
            backups=tuple(backups.get(row["id"], ())),
            alerts=tuple(alerts.get(row["id"], ())),
            services=tuple(Service(*item) for item in rows("services")),
            licenses=tuple(
                License(product, _utc(expires), _true(permanent), _true(valid), _true(locked))
                for product, expires, permanent, valid, locked in rows("license")
            ),
            replicas=tuple(Replica(*item) for item in rows("replication_details")),
            checkers=tuple((state, _number(count) or 0) for state, count in rows("checkers")),
            tenants=tuple((name, state) for name, state in rows("tenants")),
            extra=json.loads(row["extra"] or "{}"),
        )

    def system(self, sid: str) -> SapSystem | None:
        found = self.systems(sid)
        return found[0] if found else None

    # --- Tagescheck (seit 3.45.0) -------------------------------------------------------------

    def record_day(
        self, sids: Sequence[str], rules: SapSettings, now: datetime | None = None
    ) -> None:
        """Merkt je System und Tag die schlechteste Stufe und die Prüfungen mit Befund.

        Läuft nach jedem Bericht für dessen Systeme. Ein Tag behält das Schlimmste, das er
        gesehen hat: Ein Fehler am Morgen bleibt in der Ampel, auch wenn der Abend grün ist.
        """
        now = now or utc_now()
        today = self.job_day(now)
        day = today.isoformat()
        stamp = to_db_timestamp(now)
        wanted = {sid.upper() for sid in sids}
        systems = [s for s in self.systems() if s.sid.upper() in wanted]
        with self._database.transaction() as connection:
            for system in systems:
                level = system.level(now, rules)
                found = sorted(
                    {
                        f"{database.label}: {check.title}"
                        for database in system.databases
                        for check in database.problems(now, rules)
                    }
                )
                row = connection.execute(
                    "SELECT level, problems FROM sap_daily WHERE system_id = ? AND day = ?",
                    (system.id, day),
                ).fetchone()
                if row is not None:
                    level = worst([level, row["level"]])
                    found = sorted(set(found) | set(json.loads(row["problems"])))
                connection.execute(
                    "INSERT INTO sap_daily (system_id, day, level, problems, updated_at)"
                    " VALUES (?, ?, ?, ?, ?) ON CONFLICT (system_id, day) DO UPDATE SET"
                    " level = excluded.level, problems = excluded.problems,"
                    " updated_at = excluded.updated_at",
                    (system.id, day, level, json.dumps(found[:MAX_DAY_PROBLEMS]), stamp),
                )
            keep = (today - timedelta(days=KEEP_DAYS)).isoformat()
            connection.execute("DELETE FROM sap_daily WHERE day < ?", (keep,))

    def days(self, first: str) -> dict[int, dict[str, DayCheck]]:
        """Tagescheck ab ``first`` (ISO-Datum): je System-ID und Tag Stufe und Befunde."""
        result: dict[int, dict[str, DayCheck]] = {}
        with self._database.connect() as connection:
            for row in connection.execute(
                "SELECT system_id, day, level, problems FROM sap_daily WHERE day >= ?", (first,)
            ):
                result.setdefault(row["system_id"], {})[row["day"]] = DayCheck(
                    row["level"], tuple(json.loads(row["problems"]))
                )
        return result

    def job_history(self, system_id: int, first: str, client: str = "") -> list[JobDay]:
        """Jobs je Tag ab ``first`` (ISO-Datum), neueste zuerst; optional nur ein Mandant."""
        with self._database.connect() as connection:
            rows = connection.execute(
                "SELECT day, status, SUM(count) AS total FROM sap_jobs_daily"
                " WHERE system_id = ? AND day >= ? AND (? = '' OR client = ?)"
                " GROUP BY day, status",
                (system_id, first, client, client),
            ).fetchall()
        by_day: dict[str, dict[str, int]] = {}
        for row in rows:
            by_day.setdefault(row["day"], {})[row["status"]] = row["total"]
        return [JobDay(day, by_day[day]) for day in sorted(by_day, reverse=True)]

    def job_failures(self, system_id: int, client: str = "", limit: int = 200) -> list[JobFailure]:
        """Abgebrochene Jobs der letzten 90 Tage, die jüngsten zuerst."""
        with self._database.connect() as connection:
            rows = connection.execute(
                "SELECT client, job_name, job_count, ended, job_user FROM sap_job_failures"
                " WHERE system_id = ? AND (? = '' OR client = ?)"
                " ORDER BY ended DESC, id DESC LIMIT ?",
                (system_id, client, client, limit),
            ).fetchall()
        return [
            JobFailure(
                row["client"],
                row["job_name"],
                row["job_count"],
                sap_time(row["ended"]),
                row["job_user"],
            )
            for row in rows
        ]

    def alerts(self) -> list[Alert]:
        """Offene Meldungen aller Datenbanken, die schwersten zuerst."""
        found = [
            Alert(
                alert.alert_time,
                alert.host,
                alert.name,
                alert.details,
                alert.rating,
                alert.action,
                sid=system.sid,
                label=database.label,
            )
            for system in self.systems()
            for database in system.databases
            for alert in database.alerts
        ]
        found.sort(key=lambda alert: alert.alert_time, reverse=True)
        found.sort(key=lambda alert: alert.rating, reverse=True)
        return found

    def reports(self, limit: int = 100) -> list[ReportRow]:
        with self._database.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM sap_reports ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [
            ReportRow(
                from_db_timestamp(row["received_at"]),
                row["collector"],
                row["script_version"],
                row["databases"],
                row["unreachable"],
                row["query_errors"],
            )
            for row in rows
        ]
