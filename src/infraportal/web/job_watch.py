"""Welche Hintergrundläufe das Monitoring meldet, und ab wann das Backup überfällig ist.

``jobs.record_job`` zählt je Lauf, wie oft er in Folge scheiterte. Hier steht, welche davon zählen:
nur Läufe, die mit den aktuellen Einstellungen überhaupt laufen, und nur, solange der letzte Lauf
jung genug ist. Ein abgeschalteter Lauf meldet deshalb nichts.

Nicht dabei sind

- Läufe mit eigenem Alarm: Schwachstellen, Automic, Lizenzen und Zugänge, AD-Gruppen,
  Inventarisierung und kurzer Lauf (dort meldet jeder Server für sich);
- Läufe, die an einzelne Personen verschicken (Wochen- und Tagesübersicht, Abos der Berichte,
  Erinnerung an Zugriffstoken): „gescheitert“ heißt dort, dass **ein** Ziel nicht antwortet;
- Läufe, die den Alertmanager selbst lesen: Fehlt er, kommt auch dieser Alarm nicht an.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from datetime import datetime, timedelta

from ..config import Settings
from ..db import Database
from ..integrations.prometheus.exposition import Family
from ..jobs import (
    JOB_AUTO_UPDATE,
    JOB_AVAILABILITY,
    JOB_BACKUP,
    JOB_BUNDLE_WATCHDOG,
    JOB_CERTIFICATE_TICKETS,
    JOB_DOCS_REVIEW,
    JOB_EXPIRY_TASKS,
    JOB_MATURITY,
    JOB_MONITORING,
    JOB_MONITORING_SYNC,
    JOB_SOFTWARE,
    JOB_TICKET_ITEMS,
    JOB_TICKETBOARD,
    JOB_TITLES,
    health,
)
from ..monitoring.metrics_extra import job_families
from .apps import Apps

HOUR = timedelta(hours=1)
FRESH = 3 * HOUR
"""So alt darf der letzte Lauf eines Takts bis zu einer Stunde höchstens sein."""


def watched_jobs(settings: Settings, apps: Apps) -> dict[str, timedelta]:
    """Beobachtete Läufe, die gerade eingeschaltet sind, mit dem höchsten Alter des letzten Laufs.
    Die Bedingungen sind die von ``lifespan.py``."""
    found: dict[str, timedelta] = {}
    certificates = settings.certificates
    if apps.certificates is not None:
        if certificates.tickets.auto and apps.certificates.state.tickets is not None:
            minutes = certificates.tickets.interval_minutes
            found[JOB_CERTIFICATE_TICKETS] = 2 * timedelta(minutes=minutes) + HOUR
        if certificates.monitoring.enabled:
            found[JOB_MONITORING] = FRESH
    if apps.systems is not None:
        found[JOB_MATURITY] = FRESH
    if apps.software is not None:
        hours = settings.software.scan_interval_hours
        found[JOB_SOFTWARE] = 2 * timedelta(hours=hours) + HOUR
    if apps.ticketboard is not None and apps.ticketboard.state.sync is not None:
        minutes = settings.ticketboard.interval_minutes
        if minutes > 0:
            found[JOB_TICKETBOARD] = 2 * timedelta(minutes=minutes) + HOUR
    if apps.tasks is not None:
        found[JOB_EXPIRY_TASKS] = FRESH
        if apps.tasks.state.ticket_sync is not None:
            found[JOB_TICKET_ITEMS] = FRESH
    if apps.docs is not None:
        found[JOB_DOCS_REVIEW] = FRESH
    if settings.auto_update.available:
        found[JOB_AUTO_UPDATE] = FRESH
    if settings.monitoring.enabled:
        minutes = settings.monitoring.sync_minutes
        found[JOB_MONITORING_SYNC] = 2 * timedelta(minutes=minutes) + HOUR
        if apps.systems is not None:
            found[JOB_AVAILABILITY] = FRESH
        if sys.platform == "win32":
            found[JOB_BUNDLE_WATCHDOG] = FRESH
    return found


def backup_overdue_after(interval_hours: int) -> timedelta:
    """Zwei Takte und eine Stunde: Ein Backup, das sich nur verspätet, meldet nichts."""
    return 2 * timedelta(hours=interval_hours) + HOUR


def job_metrics(
    settings: Settings, apps: Apps, database: Database
) -> Callable[[datetime], list[Family]]:
    watched = watched_jobs(settings, apps)
    backup = settings.backup

    def families(now: datetime) -> list[Family]:
        states = health(database)
        failing = [
            (job, JOB_TITLES.get(job, job), state.failures)
            for job, state in sorted(states.items())
            if job in watched
            and state.failures
            and state.last_at is not None
            and now - state.last_at <= watched[job]
        ]
        reason = ""
        state = states.get(JOB_BACKUP)
        if backup is not None and state is not None:
            if now - (state.last_ok_at or state.since) > backup_overdue_after(
                backup.interval_hours
            ):
                reason = "overdue"
            elif state.failures:
                reason = "failed"
        return job_families(failing, reason)

    return families
