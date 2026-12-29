"""Messwerte der Ticket-Übersicht und des Reifegrads für Prometheus und Grafana (seit 3.29.0).

Für diese Zahlen gibt es auch Grafana-Dashboards. Die Reihen tragen nur
Zahlen und Namen von Projekten, Status, Prüfungen und Servern; keine Personen.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime

from ..integrations.prometheus.exposition import Family


@dataclass(frozen=True)
class TicketRows:
    """Stand der Ticket-Übersicht: der jüngste Zählerstand je Projekt."""

    counts: Sequence[tuple[str, int, int, int]] = ()
    """(Projekt, liegengeblieben, Termin überschritten, nicht zugewiesen)."""
    states: Sequence[tuple[str, str, str, int]] = ()
    """(Projekt, Status, Kategorie, Bestand)."""
    done_today: Mapping[str, int] = field(default_factory=dict)
    fetched_at: datetime | None = None
    """Letzter gelungener Abruf aus Azure DevOps."""


def ticket_families(rows: TicketRows) -> list[Family]:
    stale = Family(
        "portal_tickets_stale",
        "Liegengebliebene Tickets je Projekt (länger unverändert als die Frist der Priorität)",
    )
    due = Family("portal_tickets_due_passed", "Tickets mit überschrittenem Termin je Projekt")
    unassigned = Family(
        "portal_tickets_unassigned", "Nicht zugewiesene Tickets der Übersicht je Projekt"
    )
    state = Family(
        "portal_tickets_state",
        "Bestand der Tickets je Projekt und Status; category ist die Kategorie des Status in"
        " Azure DevOps (Proposed, InProgress, Resolved, Completed, Removed)",
    )
    done = Family(
        "portal_tickets_done_today", "Heute abgeschlossene Tickets je Projekt, soweit gezählt"
    )
    fetched = Family(
        "portal_tickets_last_fetch_timestamp_seconds",
        "Letzter gelungener Abruf der Ticket-Übersicht aus Azure DevOps als Unixzeit",
    )
    for project, n_stale, n_due, n_unassigned in rows.counts:
        stale.add(n_stale, project=project)
        due.add(n_due, project=project)
        unassigned.add(n_unassigned, project=project)
    for project, name, category, count in rows.states:
        state.add(count, project=project, state=name, category=category or "none")
    for project, count in rows.done_today.items():
        done.add(count, project=project)
    if rows.fetched_at is not None:
        fetched.add(int(rows.fetched_at.timestamp()))
    return [stale, due, unassigned, state, done, fetched]


@dataclass(frozen=True)
class MaturityRows:
    """Reifegrad der Server, so wie die Seite „Reifegrad“ ihn zeigt."""

    average: int | None = None
    bands: Mapping[str, int] = field(default_factory=dict)
    """Zahl der Server je Stufe (gut, mittel, schwach, ohne)."""
    checks: Sequence[tuple[str, str, int, int]] = ()
    """(Schlüssel, Titel, erfüllt, nicht erfüllt) je Prüfung."""
    servers: Sequence[tuple[str, int, int]] = ()
    """(Server, Nummer, Reifegrad in Prozent) für bewertete Server."""
    levels: Sequence[tuple[str, int, str]] = ()
    """(Server, Nummer, Stufe) für bewertete Server. Die Stufe folgt nicht allein aus dem
    Prozentwert, sie kann gedeckelt sein."""


MATURITY_LEVELS = {"schwach": 1, "mittel": 2, "gut": 3}


@dataclass(frozen=True)
class LoadRow:
    """Auslastung eines Servers (seit 3.60.0): Anteile von 0 bis 1, None = kein aktueller Wert."""

    server: str
    server_id: int
    cpu: float | None = None
    memory_available: float | None = None
    memory_available_bytes: int | None = None
    thresholds: Mapping[tuple[str, str], float] = field(default_factory=dict)
    """(cpu|memory, warning|critical) → Schwelle; leer = Auslastung wird nicht überwacht."""


def load_families(rows: Sequence[LoadRow]) -> list[Family]:
    cpu = Family(
        "portal_system_cpu_usage_ratio",
        "Mittlere CPU-Auslastung zwischen den letzten beiden Läufen (0 bis 1)",
    )
    memory = Family(
        "portal_system_memory_available_ratio",
        "Verfügbarer Anteil des Arbeitsspeichers beim letzten Lauf (0 bis 1)",
    )
    memory_bytes = Family(
        "portal_system_memory_available_bytes", "Verfügbarer Arbeitsspeicher in Byte"
    )
    threshold = Family(
        "portal_system_load_threshold_ratio",
        "Schwelle der Auslastung je Server: resource cpu = Auslastung über, memory = verfügbar"
        " unter; fehlt die Reihe, wird die Auslastung des Servers nicht überwacht",
    )
    for row in rows:
        base = {"server": row.server, "server_id": row.server_id}
        if row.cpu is not None:
            cpu.add(row.cpu, **base)
        if row.memory_available is not None:
            memory.add(round(row.memory_available, 4), **base)
        if row.memory_available_bytes is not None:
            memory_bytes.add(row.memory_available_bytes, **base)
        for (resource, level), value in row.thresholds.items():
            threshold.add(value, resource=resource, level=level, **base)
    return [cpu, memory, memory_bytes, threshold]


def waiting_families(rows: list[tuple[str, int, str, str]]) -> list[Family]:
    """Dienste, die der automatische Start wegen einer Voraussetzung nicht startet (seit 3.60.0).

    Je Zeile Server, Nummer, Dienst und die Voraussetzungen, die nicht laufen.
    """
    waiting = Family(
        "portal_system_service_waiting",
        "Dienst steht und wird nicht automatisch gestartet, weil eine Voraussetzung nicht"
        " läuft; 1 je Dienst",
    )
    for server, server_id, service, requirement in rows:
        waiting.add(1, server=server, server_id=server_id, service=service, requirement=requirement)
    return [waiting]


def job_families(failing: Sequence[tuple[str, str, int]], backup_problem: str) -> list[Family]:
    """Hintergrundläufe des Portals: (Lauf, Titel, Fehlschläge in Folge) und der Zustand des
    Backups, ``failed``, ``overdue`` oder leer. Läuft alles, sind beide Reihen leer."""
    failures = Family(
        "portal_job_failures",
        "Gescheiterte Hintergrundläufe des Portals in Folge, nur eingeschaltete Läufe",
    )
    backup = Family(
        "portal_backup_problem",
        "1, solange das Backup des Portals ein Problem hat; reason failed = zuletzt gescheitert,"
        " overdue = seit mehr als zwei Takten kein gelungenes",
    )
    for job, title, count in failing:
        failures.add(count, job_name=job, title=title)
    if backup_problem:
        backup.add(1, reason=backup_problem)
    return [failures, backup]


def api_token_families(rows: list[tuple[str, float]]) -> list[Family]:
    """Ablauf der API-Tokens (seit 4.0.0): je Client der Zeitpunkt in Unix-Sekunden. Nur Tokens
    mit Ablauf, die nicht gesperrt sind; ein abgelaufenes bleibt, bis es gelöscht ist."""
    expiry = Family(
        "portal_api_token_expiry_timestamp_seconds",
        "Ablauf eines API-Tokens in Unix-Sekunden, je Client",
    )
    for client, moment in rows:
        expiry.add(moment, client=client)
    return [expiry]


def maturity_families(rows: MaturityRows) -> list[Family]:
    average = Family(
        "portal_maturity_average_percent",
        "Durchschnittlicher Reifegrad der bewerteten Server in Prozent",
    )
    bands = Family("portal_maturity_servers", "Server je Stufe des Reifegrads")
    checks = Family(
        "portal_maturity_check_servers",
        "Server je Prüfung des Reifegrads; result passed = erfüllt, failed = nicht erfüllt",
    )
    servers = Family("portal_system_maturity_percent", "Reifegrad je Server in Prozent")
    if rows.average is not None:
        average.add(rows.average)
    for band, count in rows.bands.items():
        bands.add(count, band=band)
    for key, title, passed, failed in rows.checks:
        checks.add(passed, check=key, title=title, result="passed")
        checks.add(failed, check=key, title=title, result="failed")
    for name, number, score in rows.servers:
        servers.add(score, server=name, server_id=number)
    levels = Family(
        "portal_system_maturity_level", "Stufe des Reifegrads: 1 schwach, 2 mittel, 3 gut"
    )
    for name, number, band in rows.levels:
        levels.add(MATURITY_LEVELS[band], server=name, server_id=number)
    return [average, bands, checks, servers, levels]
