"""Erreichbarkeit im Modus „extern“ (seit 3.10.0, Stufe 3): Zulieferer prüfen und melden.

Server mit Inventarisierung „extern“ erreicht das Portal nicht selbst. Das Sammelskript auf dem
Verwaltungsrechner (der Zulieferer) holt mit dem Schalter ``-Heartbeat`` bzw. ``--heartbeat``
seine Prüfaufträge, prüft und meldet die Ergebnisse. Prüfaufträge enthalten nur Ziele, nie
Zugangsdaten. Die Ergebnisse stehen in ``/metrics`` in derselben Form wie die des Blackbox
Exporters, damit dieselben Regeln beide Wege abdecken.

Der Name des Zulieferers ist eine Angabe des Skripts und nicht geprüft: Wer ein
Token mit Schreibrecht für Systeme hat, kann für jeden Server melden (derselbe Stand wie bei den
Meldungen der Server).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from ..db import Database, from_db_timestamp, to_db_timestamp, utc_now
from ..dnslookup import is_hostname
from ..systems.models import INVENTORY_EXTERN
from .probes import (
    CHECK_HEARTBEAT,
    CHECK_HTTP,
    CHECK_PING,
    CHECK_PORT,
    KIND_HTTP,
    KIND_ICMP,
    KIND_TCP,
    Check,
    HttpOptions,
)

MAX_COLLECTOR = 253
MAX_RESULTS = 5000
STALE_SECONDS = 240
"""Älter als drei ausgebliebene Läufe (jede Minute) plus Spiel: Das Ergebnis zählt nicht mehr.
Vorgabe; seit 3.34.0 folgt die Frist ``MonitoringSettings.collector_stale_seconds``."""
CHECKS = (CHECK_HEARTBEAT, CHECK_PORT, CHECK_HTTP, CHECK_PING)


class HeartbeatError(ValueError):
    """Meldung eines Zulieferers passt nicht; der Text nennt das Feld."""


def clean_collector(raw: object) -> str:
    name = raw.strip().lower() if isinstance(raw, str) else ""
    if not name or len(name) > MAX_COLLECTOR or not is_hostname(name):
        raise HeartbeatError("collector: der Name des meldenden Rechners, am besten der FQDN")
    return name


@dataclass(frozen=True)
class Job:
    """Eine Prüfung für den Zulieferer."""

    check: str
    kind: str
    target: str
    """Name mit Port (tcp), Adresse (http) oder Name (icmp)."""
    probe: str
    """Anzeige der Prüfung; mit Server und ``check`` eindeutig, kommt im Ergebnis zurück."""
    keyword: str = ""
    options: HttpOptions = field(default_factory=HttpOptions)
    """Nur http (seit 3.64.0): Statuscodes, Text, der fehlen muss, Weiterleitung, Zertifikat."""


@dataclass(frozen=True)
class ServerJobs:
    server: str
    system_id: int
    jobs: tuple[Job, ...]


@dataclass(frozen=True)
class ExternalResult:
    server: str
    system_id: int
    check: str
    probe: str
    success: bool
    duration: float | None
    checked_at: datetime
    collector: str
    parent: str = ""


@dataclass(frozen=True)
class Collector:
    name: str
    last_seen: datetime
    results: int
    servers: int


class ExternalProbes:
    def __init__(self, database: Database, stale_seconds: int = STALE_SECONDS) -> None:
        self._db = database
        self.stale_seconds = stale_seconds

    # -- Prüfaufträge --

    def jobs(
        self,
        collector: str,
        systems: Sequence[object],
        checks: Sequence[Check],
        methods: dict[int, str],
        *,
        winrm_port: int,
        ssh_port: int,
    ) -> list[ServerJobs]:
        """Aufträge für die Server auf „extern“, die diesem Zulieferer gehören oder noch keinem."""
        owners = self.owners()
        by_system: dict[int, list[Check]] = {}
        for check in checks:
            by_system.setdefault(check.system_id, []).append(check)
        found: list[ServerJobs] = []
        for system in systems:
            if system.inventory != INVENTORY_EXTERN:  # type: ignore[attr-defined]
                continue
            system_id: int = system.id  # type: ignore[attr-defined]
            if owners.get(system_id, collector) != collector:
                continue
            name: str = system.name  # type: ignore[attr-defined]
            port = ssh_port if methods.get(system_id) == "ssh" else winrm_port
            if system.os_family == "linux" and system_id not in methods:  # type: ignore[attr-defined]
                port = ssh_port
            jobs = [Job(CHECK_HEARTBEAT, KIND_TCP, f"{name}:{port}", f"Port {port}")]
            for check in by_system.get(system_id, []):
                if check.kind == KIND_TCP:
                    jobs.append(
                        Job(
                            CHECK_PORT,
                            KIND_TCP,
                            f"{name}:{check.target}",
                            f"Port {check.target}",
                        )
                    )
                elif check.kind == KIND_ICMP:
                    jobs.append(Job(CHECK_PING, KIND_ICMP, name, "Ping"))
                elif check.kind == KIND_HTTP:
                    jobs.append(
                        Job(
                            CHECK_HTTP,
                            KIND_HTTP,
                            check.target,
                            check.target,
                            check.keyword,
                            check.options,
                        )
                    )
            found.append(ServerJobs(name, system_id, tuple(jobs)))
        return found

    # -- Ergebnisse --

    def store(
        self, collector: str, results: object, *, now: datetime | None = None
    ) -> tuple[int, int]:
        """Ergebnisse eines Laufs speichern; (übernommen, unbekannte Server).

        Jeder Lauf ist ein Lebenszeichen des Zulieferers, auch ohne Ergebnis. Ergebnisse für
        Server, die das Portal nicht kennt oder die nicht auf „extern“ stehen, zählen nicht.
        """
        if not isinstance(results, list):
            raise HeartbeatError("results: Liste erwartet")
        if len(results) > MAX_RESULTS:
            raise HeartbeatError(f"results: höchstens {MAX_RESULTS}")
        moment = now or utc_now()
        stamp = to_db_timestamp(moment)
        cleaned: list[tuple[str, str, str, int, float | None]] = []
        for index, raw in enumerate(results):
            if not isinstance(raw, dict):
                raise HeartbeatError(f"results[{index}]: Objekt erwartet")
            server = raw.get("server")
            check = raw.get("check")
            probe = raw.get("probe")
            success = raw.get("success")
            duration = raw.get("duration_seconds")
            if not isinstance(server, str) or not server.strip() or len(server) > 253:
                raise HeartbeatError(f"results[{index}].server: Name erwartet")
            if check not in CHECKS:
                raise HeartbeatError(f"results[{index}].check: eine von {', '.join(CHECKS)}")
            if not isinstance(probe, str) or not probe or len(probe) > 300:
                raise HeartbeatError(f"results[{index}].probe: Text bis 300 Zeichen")
            if not isinstance(success, bool):
                raise HeartbeatError(f"results[{index}].success: true oder false")
            if duration is not None and (
                isinstance(duration, bool)
                or not isinstance(duration, (int, float))
                or not 0 <= duration <= 3600
            ):
                raise HeartbeatError(f"results[{index}].duration_seconds: Zahl von 0 bis 3600")
            cleaned.append(
                (
                    server.strip().lower(),
                    check,
                    probe,
                    int(success),
                    float(duration) if duration is not None else None,
                )
            )
        stored = unknown = 0
        with self._db.transaction() as conn:
            known = {
                row["name"].lower(): (row["id"], row["collector"])
                for row in conn.execute(
                    "SELECT id, name, collector FROM systems WHERE inventory = ?",
                    (INVENTORY_EXTERN,),
                )
            }
            touched: set[int] = set()
            for server, check, probe, success, duration in cleaned:
                entry = known.get(server)
                if entry is None:
                    unknown += 1
                    continue
                system_id, owner = entry
                if not owner:
                    # Die erste Meldung legt fest, welcher Zulieferer den Server prüft.
                    conn.execute(
                        "UPDATE systems SET collector = ? WHERE id = ?", (collector, system_id)
                    )
                    known[server] = (system_id, collector)
                conn.execute(
                    "INSERT INTO probe_results (system_id, check_kind, probe, success,"
                    " duration, checked_at, collector) VALUES (?, ?, ?, ?, ?, ?, ?)"
                    " ON CONFLICT (system_id, check_kind, probe) DO UPDATE SET"
                    " success = excluded.success, duration = excluded.duration,"
                    " checked_at = excluded.checked_at, collector = excluded.collector",
                    (system_id, check, probe, success, duration, stamp, collector),
                )
                touched.add(system_id)
                stored += 1
            conn.execute(
                "INSERT INTO collectors (name, last_seen, results, servers) VALUES (?, ?, ?, ?)"
                " ON CONFLICT (name) DO UPDATE SET last_seen = excluded.last_seen,"
                " results = excluded.results, servers = excluded.servers",
                (collector, stamp, stored, len(touched)),
            )
            # Was lange niemand mehr gemeldet hat (Prüfung gelöscht, Server umgestellt), fällt weg.
            old = to_db_timestamp(moment - timedelta(days=1))
            conn.execute("DELETE FROM probe_results WHERE checked_at < ?", (old,))
        return stored, unknown

    def results(self, *, now: datetime | None = None) -> list[ExternalResult]:
        """Aktuelle Ergebnisse der Server auf „extern“; veraltete zählen nicht mehr."""
        limit = to_db_timestamp((now or utc_now()) - timedelta(seconds=self.stale_seconds))
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT r.*, s.name, p.name AS parent FROM probe_results r"
                " JOIN systems s ON s.id = r.system_id"
                " LEFT JOIN systems p ON p.id = s.parent_id"
                " WHERE s.inventory = ? AND r.checked_at >= ?"
                " ORDER BY s.name COLLATE NOCASE, r.check_kind, r.probe",
                (INVENTORY_EXTERN, limit),
            ).fetchall()
        return [
            ExternalResult(
                server=row["name"],
                system_id=row["system_id"],
                check=row["check_kind"],
                probe=row["probe"],
                success=bool(row["success"]),
                duration=row["duration"],
                checked_at=from_db_timestamp(row["checked_at"]),
                collector=row["collector"],
                parent=row["parent"] or "",
            )
            for row in rows
        ]

    # -- Zulieferer --

    def collectors(self) -> list[Collector]:
        with self._db.connect() as conn:
            rows = conn.execute("SELECT * FROM collectors ORDER BY name").fetchall()
        return [
            Collector(
                row["name"], from_db_timestamp(row["last_seen"]), row["results"], row["servers"]
            )
            for row in rows
        ]

    def owners(self) -> dict[int, str]:
        """System -> Zulieferer, der es prüft."""
        with self._db.connect() as conn:
            return {
                row["id"]: row["collector"]
                for row in conn.execute("SELECT id, collector FROM systems WHERE collector <> ''")
            }

    def assign(self, system_id: int, collector: str) -> bool:
        """Zulieferer aus einer Meldung merken, wenn noch keiner feststeht; True = gesetzt."""
        with self._db.transaction() as conn:
            cursor = conn.execute(
                "UPDATE systems SET collector = ? WHERE id = ? AND collector = ''",
                (collector, system_id),
            )
        return cursor.rowcount == 1

    def set_owner(self, system_id: int, collector: str) -> None:
        """Zuordnung ändern oder (leer) aufheben; das macht ein Admin auf der Serverseite."""
        with self._db.transaction() as conn:
            conn.execute("UPDATE systems SET collector = ? WHERE id = ?", (collector, system_id))

    def forget(self, name: str) -> bool:
        """Einen Zulieferer, den es nicht mehr gibt, samt Zuordnungen entfernen."""
        with self._db.transaction() as conn:
            conn.execute("UPDATE systems SET collector = '' WHERE collector = ?", (name,))
            return conn.execute("DELETE FROM collectors WHERE name = ?", (name,)).rowcount == 1
