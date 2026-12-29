"""Letzter Lauf der regelmäßigen Aufgaben, sichtbar auf der Seite Info."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol

from .db import Database, from_db_timestamp, to_db_timestamp, utc_now

logger = logging.getLogger(__name__)

JOB_BACKUP = "backup"
JOB_CERTIFICATE_TICKETS = "certificate_tickets"
JOB_MONITORING = "monitoring"
JOB_INVENTORY = "inventory"
JOB_MONITORING_SYNC = "monitoring_sync"
JOB_STATE = "inventory_state"
JOB_VULNERABILITIES = "vulnerabilities"
JOB_TICKETBOARD = "ticketboard"
JOB_ADWATCH = "adwatch"
JOB_AD_ORDERS = "ad_orders"
JOB_AUTOMIC = "automic"
JOB_LICENSES = "licenses"
JOB_WEEKLY = "notifications_weekly"
JOB_TASKS_DAILY = "tasks_daily"
JOB_FIREWALL_PORTS = "firewall_ports"
JOB_REPORT_ABOS = "report_abos"
JOB_DEVOPS_REMINDER = "devops_reminder"
JOB_EXPIRY_TASKS = "expiry_tasks"
JOB_MATURITY = "maturity"
JOB_REPORT_STOCK = "report_stock"
JOB_SOFTWARE = "software_scan"
JOB_ALERT_MEMORY = "alert_memory"
JOB_AVAILABILITY = "availability"
JOB_TICKET_ITEMS = "tasks_ticket_items"
JOB_DOCS_REVIEW = "docs_review"
JOB_BUNDLE_WATCHDOG = "monitoring_watchdog"
JOB_AUTO_UPDATE = "auto_update"
JOB_MAINTENANCE_END = "maintenance_end"
JOB_INSTALL_MAINTENANCE = "install_maintenance"
JOB_TITLES = {
    JOB_BACKUP: "Backup",
    JOB_CERTIFICATE_TICKETS: "Tickets für Zertifikate",
    JOB_MONITORING: "Überwachung der Adressen",
    JOB_INVENTORY: "Inventarisierung der Systeme",
    JOB_MONITORING_SYNC: "Abgleich des Monitorings",
    JOB_STATE: "Kurzer Lauf der Systeme (Zustand)",
    JOB_VULNERABILITIES: "Abruf der Schwachstellen",
    JOB_TICKETBOARD: "Abruf der Ticket-Übersicht",
    JOB_ADWATCH: "Prüfung der AD-Gruppen",
    JOB_AD_ORDERS: "Prüfung der AD-Aufträge",
    JOB_AUTOMIC: "Abruf aus Automic",
    JOB_LICENSES: "Abruf für Lizenzen und Zugänge",
    JOB_WEEKLY: "Wochenübersicht der Benachrichtigungen",
    JOB_TASKS_DAILY: "Tagesübersicht der Aufgaben",
    JOB_FIREWALL_PORTS: "Portprüfung der Firewall-Regeln",
    JOB_REPORT_ABOS: "Abos der Berichte",
    JOB_DEVOPS_REMINDER: "Erinnerung an ablaufende Zugriffstoken",
    JOB_EXPIRY_TASKS: "Aufgaben aus Abläufen",
    JOB_MATURITY: "Reifegrad des Tages",
    JOB_REPORT_STOCK: "Bestand des Tages für die Berichte",
    JOB_SOFTWARE: "Einlesen der Software",
    JOB_ALERT_MEMORY: "Beginn der Alarme merken",
    JOB_AVAILABILITY: "Verfügbarkeit je Tag",
    JOB_TICKET_ITEMS: "Abgleich der Ticket-Punkte in Aufgaben",
    JOB_DOCS_REVIEW: "Abgleich und Prüffristen der Dokumentation",
    JOB_BUNDLE_WATCHDOG: "Wächter der Monitoring-Dienste (nur Windows)",
    JOB_MAINTENANCE_END: "Meldung nach einer Wartung",
    JOB_INSTALL_MAINTENANCE: "Wartung während Installationen",
    JOB_AUTO_UPDATE: "Automatisches Update planen (nur Windows)",
}
SUMMARY_LIMIT = 200
"""So lang wird die Kurzfassung eines gescheiterten Laufs höchstens."""
ORIGIN_FRAMES = 4
"""So viele Codestellen nennt die Logzeile: die innersten, wo der Fehler entstand."""


@dataclass(frozen=True)
class JobRun:
    job: str
    finished_at: datetime
    ok: bool
    summary: str


@dataclass(frozen=True)
class JobHealth:
    failures: int
    """Gescheiterte Läufe in Folge; 0, sobald einer gelang."""
    last_at: datetime | None
    last_ok_at: datetime | None
    since: datetime
    """Seit wann das Portal den Lauf beobachtet; zählt, solange noch keiner gelang."""


def record_job(database: Database, job: str, *, ok: bool, summary: str) -> None:
    """Hält den Lauf fest; ein Fehler dabei darf die eigentliche Aufgabe nie stören."""
    now = to_db_timestamp(utc_now())
    try:
        with database.transaction() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO job_runs (job, finished_at, ok, summary)"
                " VALUES (?, ?, ?, ?)",
                (job, now, int(ok), summary),
            )
            conn.execute(
                "INSERT INTO job_health (job, failures, last_at, last_ok_at, since)"
                " VALUES (:job, :failed, :now, :good, :now) ON CONFLICT (job) DO UPDATE SET"
                " failures = CASE WHEN :failed THEN failures + 1 ELSE 0 END,"
                " last_at = :now, last_ok_at = COALESCE(:good, last_ok_at)",
                {"job": job, "failed": int(not ok), "now": now, "good": now if ok else None},
            )
    except sqlite3.Error as exc:
        logger.warning("Lauf von %s nicht festgehalten: %s", job, type(exc).__name__)


def last_runs(database: Database) -> dict[str, JobRun]:
    with database.connect() as conn:
        rows = conn.execute("SELECT job, finished_at, ok, summary FROM job_runs").fetchall()
    return {
        row["job"]: JobRun(
            job=row["job"],
            finished_at=from_db_timestamp(row["finished_at"]),
            ok=bool(row["ok"]),
            summary=row["summary"],
        )
        for row in rows
    }


def watch_job(database: Database, job: str) -> None:
    """Ab jetzt beobachten, auch wenn der Lauf noch nie lief; ein bestehender Stand bleibt.
    Wie ``record_job`` wirft es nicht."""
    try:
        with database.transaction() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO job_health (job, since) VALUES (?, ?)",
                (job, to_db_timestamp(utc_now())),
            )
    except sqlite3.Error as exc:
        logger.warning("Beobachtung von %s nicht begonnen: %s", job, type(exc).__name__)


def health(database: Database) -> dict[str, JobHealth]:
    """Zustand je Lauf für das Monitoring (web/job_watch.py)."""
    with database.connect() as conn:
        rows = conn.execute(
            "SELECT job, failures, last_at, last_ok_at, since FROM job_health"
        ).fetchall()
    return {
        r["job"]: JobHealth(
            r["failures"],
            from_db_timestamp(r["last_at"]) if r["last_at"] else None,
            from_db_timestamp(r["last_ok_at"]) if r["last_ok_at"] else None,
            from_db_timestamp(r["since"]),
        )
        for r in rows
    }


# --- Zeitplan ------------------------------------------------------------------------------------


def _origin(exc: Exception) -> str:
    """Die Codestellen der Ausnahme, außen nach innen: ``service.py:120 > client.py:88``."""
    frames = traceback.extract_tb(exc.__traceback__)[-ORIGIN_FRAMES:]
    return " > ".join(f"{Path(frame.filename).name}:{frame.lineno}" for frame in frames)


def log_failure(
    log: logging.Logger,
    job: str,
    exc: Exception,
    *,
    expected: tuple[type[Exception], ...] = (),
    expected_level: int = logging.WARNING,
) -> str:
    """Die eine Logzeile eines gescheiterten Laufs; liefert die Kurzfassung für ``record_job``.

    Von einer unerwarteten Ausnahme steht nur der Typ da: Ihre Meldung könnte Zugangsdaten oder
    Teile einer Antwort wiederholen. Statt des Tracebacks, der die Meldung enthielte, stehen im
    Protokoll die Codestellen; in der Kurzfassung fehlen sie. ``expected`` nennt Ausnahmen, deren
    Meldung für die Anzeige gemacht ist (die Gegenstelle antwortet nicht); sie steht dahinter,
    und die Zeile hat die Stufe ``expected_level`` statt ERROR.
    """
    reason = type(exc).__name__
    level = logging.ERROR
    if isinstance(exc, expected):
        reason = f"{reason}: {exc}"[:SUMMARY_LIMIT]
        level = expected_level
        where = ""
    else:
        where = f", {origin}" if (origin := _origin(exc)) else ""
    title = JOB_TITLES.get(job, job)
    log.log(level, "Zeitplan %s: Lauf fehlgeschlagen (%s)%s", title, reason, where)
    return reason


class DueRun(Protocol):
    """Ein Abruf mit eigenem Takt: ``due()`` liest den letzten Lauf, ``run()`` hält ihn fest."""

    def due(self) -> bool: ...

    def run(self) -> object: ...


def run_if_due(sync: DueRun) -> None:
    """Ein Takt für ``run_periodic``: fragen, ob der Lauf fällig ist, und ihn dann ausführen."""
    if sync.due():
        sync.run()


async def run_periodic[T](
    job: str,
    run: Callable[[], T],
    *,
    interval: float,
    log: logging.Logger,
    first_delay: float = 0.0,
    database: Database | None = None,
    summary: Callable[[T], str] | None = None,
    expected: tuple[type[Exception], ...] = (),
    expected_level: int = logging.WARNING,
) -> None:
    """Eine Hintergrundschleife: ``run`` ausführen, ``interval`` Sekunden warten, von vorn.

    ``run`` läuft im Threadpool, nie im Event-Loop. Eine Ausnahme
    beendet die Schleife nicht; sie ergibt die Logzeile aus ``log_failure``. Enden kann die
    Schleife nur durch Abbruch der Task (``CancelledError``).

    ``first_delay`` wartet einmal vor dem ersten Lauf. Mit ``database`` hält die Schleife selbst
    jeden Lauf für die Seite Info fest: gelungen mit ``summary(Ergebnis)``, gescheitert mit der
    Kurzfassung der Logzeile. Ohne ``database`` tut das der Lauf selbst; dann schreibt die
    Schleife nichts, weil mancher Lauf seine Fälligkeit aus diesem Eintrag liest.
    """

    def once() -> None:
        try:
            result = run()
            text = summary(result) if summary is not None else None
        except Exception as exc:  # Ein Fehler darf den Zeitplan nicht beenden.
            reason = log_failure(log, job, exc, expected=expected, expected_level=expected_level)
            if database is not None:
                record_job(database, job, ok=False, summary=reason)
            return
        if database is not None and text is not None:
            record_job(database, job, ok=True, summary=text)

    if first_delay > 0:
        await asyncio.sleep(first_delay)
    while True:
        await asyncio.to_thread(once)
        await asyncio.sleep(interval)
