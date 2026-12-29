"""Monitoring: den ersten Beginn eines Alarms merken (seit 3.63.0).

Der Alertmanager hält Alarme nur im Arbeitsspeicher, und Prometheus lässt einen Alarm nach
einem Neustart neu beginnen. Nach jedem Update des Bündels stand deshalb in der Spalte „Seit“
der Zeitpunkt des Updates statt des Zeitpunkts, seit dem der Zustand gemeldet wird.

Hier steht je Alarm (Fingerabdruck des Alertmanagers, also Name und Labels) der früheste
Beginn, den das Portal gesehen hat. Ein Lauf je Minute frischt ``last_seen`` auf; erst wenn ein
Alarm länger als ``FORGET_MINUTES`` nicht mehr aktiv war, gilt er als beendet und der Eintrag
verschwindet. Ein Ausfall des Alertmanagers löscht nichts: Vergessen wird nur nach einer
gelungenen Abfrage, und erst nachdem die noch aktiven Alarme aufgefrischt sind.

Grenzen: Das Portal kennt den Beginn erst ab dem Zeitpunkt, zu dem es den Alarm zum ersten
Mal sieht. Endet ein Alarm und beginnt innerhalb von ``FORGET_MINUTES`` wieder, zählt er als
derselbe und behält seinen ersten Beginn.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from dataclasses import replace
from datetime import datetime, timedelta

from ..db import Database, from_db_timestamp, to_db_timestamp, utc_now
from ..jobs import JOB_ALERT_MEMORY, run_periodic
from .alerthistory import AlertHistory
from .alertmanager import Alert, BundleError

logger = logging.getLogger(__name__)

FORGET_MINUTES = 60
TICK_SECONDS = 60


class AlertMemory:
    def __init__(self, database: Database) -> None:
        self._db = database

    def observe(
        self, alerts: Iterable[Alert], now: datetime, *, forget: bool = False
    ) -> list[Alert]:
        """Merkt sich den Beginn der Alarme und gibt sie mit ``began_at`` zurück.

        ``forget`` nur, wenn ``alerts`` alle aktiven Alarme sind (der Lauf im Hintergrund):
        Die Alarmliste eines auf Sachgebiete Eingeschränkten ist unvollständig.
        """
        alerts = list(alerts)
        stamp = to_db_timestamp(now)
        known: dict[str, datetime] = {}
        with self._db.connect() as conn:
            for alert in alerts:
                if not alert.fingerprint or alert.starts_at is None:
                    continue
                conn.execute(
                    "INSERT INTO alert_begin (fingerprint, began_at, last_seen) VALUES (?, ?, ?)"
                    " ON CONFLICT(fingerprint) DO UPDATE SET last_seen = excluded.last_seen,"
                    " began_at = MIN(began_at, excluded.began_at)",
                    (alert.fingerprint, to_db_timestamp(alert.starts_at), stamp),
                )
            if forget:
                limit = to_db_timestamp(now - timedelta(minutes=FORGET_MINUTES))
                conn.execute("DELETE FROM alert_begin WHERE last_seen < ?", (limit,))
                # „Ich kümmere mich“ endet mit dem Alarm.
                conn.execute(
                    "DELETE FROM alert_claim WHERE fingerprint NOT IN"
                    " (SELECT fingerprint FROM alert_begin)"
                )
            for row in conn.execute("SELECT fingerprint, began_at FROM alert_begin"):
                known[row["fingerprint"]] = from_db_timestamp(row["began_at"])
            claims = {
                row["fingerprint"]: (row["username"], from_db_timestamp(row["claimed_at"]))
                for row in conn.execute("SELECT fingerprint, username, claimed_at FROM alert_claim")
            }
        return [
            replace(
                a,
                began_at=known.get(a.fingerprint),
                claimed_by=claims.get(a.fingerprint, ("", None))[0],
                claimed_at=claims.get(a.fingerprint, ("", None))[1],
            )
            for a in alerts
        ]


def _tick(
    memory: AlertMemory, alerts: Callable[[], list[Alert]], history: AlertHistory | None
) -> int:
    now, found = utc_now(), alerts()
    memory.observe(found, now, forget=True)
    if history is not None:
        history.observe(found, now)
    return len(found)


async def run_alert_memory(
    memory: AlertMemory,
    alerts: Callable[[], list[Alert]],
    database: Database | None = None,
    history: AlertHistory | None = None,
) -> None:
    """Je Minute die aktiven Alarme lesen, damit ein Neustart ihren Beginn nicht verliert; mit
    ``history`` hält derselbe Lauf ihren Verlauf für die Alarmstatistik fest.

    Alertmanager nicht erreichbar (``BundleError``): nichts vergessen, nächster Versuch im Takt.
    Das steht je Minute nur auf der Stufe DEBUG im Protokoll; mit ``database`` zeigt es die
    Seite Info."""
    await run_periodic(
        JOB_ALERT_MEMORY,
        lambda: _tick(memory, alerts, history),
        interval=TICK_SECONDS,
        log=logger,
        database=database,
        summary=lambda active: f"{active} Alarme aktiv",
        expected=(BundleError,),
        expected_level=logging.DEBUG,
    )
