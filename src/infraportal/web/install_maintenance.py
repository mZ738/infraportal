"""Verbindet Software mit dem Monitoring: Während einer Installation sind die Alarme des Servers
stumm (Einstellung ``SOFTWARE_AUTO_MAINTENANCE``, Vorgabe aus).

Die Anwendungen dürfen einander nicht importieren; Software kennt nur ``software/maintenance.py``.

**Nie ewig stumm.** Die Stummschaltung steht mit festem Ende im Alertmanager: Zeitgrenze der
Installation plus :data:`RESERVE`, höchstens :data:`MAX_LENGTH`. Sie läuft also auch ab, wenn das
Portal steht. Früher beendet sie ein Takt, der seinen Stand aus der Datenbank liest und deshalb
nach einem Neustart des Portals weitermacht:

1. Der Auftrag ist beendet (auch abgebrochen oder durch einen Neustart des Portals unterbrochen).
2. Hat er einen Neustart des Servers ausgelöst: Der Server war weg und antwortet wieder, seitdem
   sind :data:`SETTLE` vergangen.
3. Kein Alarm des Servers, der erst in der Wartung begann, ist noch aktiv, höchstens aber
   :data:`HOLD`. Die Regeln halten einen Alarm nach der Störung 30 Minuten fest
   (``generate.KEEP_FIRING``); ohne dieses Warten meldete der Alertmanager jeden Neustart
   nachträglich als Ausfall.

Danach greift „Nach der Wartung“ (``monitoring/maintenance_end.py``) wie bei jeder Wartung.
"""

from __future__ import annotations

import logging
import socket
from collections.abc import Callable
from datetime import datetime, timedelta
from sqlite3 import Row

from ..audit import AuditLog
from ..config import MONITORING_APP, Settings
from ..db import Database, from_db_timestamp, to_db_timestamp, utc_now
from ..jobs import JOB_INSTALL_MAINTENANCE, run_periodic
from ..monitoring.alertmanager import Alert, AlertmanagerClient, BundleError
from ..monitoring.maintenance_scope import SCOPE_SERVER, SERVER_LABEL, Scope
from ..software.deploy import ACTIVE_STATES

logger = logging.getLogger("infraportal.software.maintenance")

RESERVE = timedelta(minutes=60)
"""Zugabe zur Zeitgrenze: Neustart des Servers und Nachlauf der Alarme."""
MAX_LENGTH = timedelta(hours=2)
SETTLE = timedelta(minutes=5)
"""So lange nach der Rückkehr des Servers laufen seine Dienste noch an."""
HOLD = timedelta(minutes=35)
NEVER_DOWN = timedelta(minutes=20)
"""Antwortet der Server nach dem ausgelösten Neustart so lange weiter, war er kurz weg oder
startet nicht neu; dann gilt er als wieder da."""
TICK_SECONDS = 30
_CONNECT_SECONDS = 3.0


def answers(host: str, port: int) -> bool:
    """Nimmt der Server Verbindungen auf dem Port für WinRM an?"""
    try:
        with socket.create_connection((host, port), timeout=_CONNECT_SECONDS):
            return True
    except OSError:
        return False


class InstallMaintenance:
    def __init__(
        self,
        database: Database,
        client: AlertmanagerClient,
        *,
        timeout_minutes: int,
        reachable: Callable[[str], bool],
        audit: AuditLog | None = None,
        now: Callable[[], datetime] = utc_now,
    ) -> None:
        self._db = database
        self._client = client
        self._length = min(timedelta(minutes=timeout_minutes) + RESERVE, MAX_LENGTH)
        self._reachable = reachable
        self._audit = audit
        self._now = now

    # -- vom Auftrag (software/maintenance.py) -----------------------------------------------

    def begin(self, job_id: int, server: str, what: str, actor: str) -> None:
        """Alarme des Servers stummschalten. Wirft nie: Ohne Alertmanager läuft die Installation
        trotzdem, nur eben mit Alarmen."""
        now = self._now()
        try:
            matchers, _regex = Scope(SCOPE_SERVER, server=server).matchers()
            silence = self._client.create_silence(
                matchers,
                hours=self._length / timedelta(hours=1),
                created_by=actor,
                comment=f"Wartung: Installation von {what} (Auftrag {job_id}), endet von selbst",
                starts_at=now,
            )
            with self._db.transaction() as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO install_maintenance"
                    " (job_id, server, silence, started_at, ends_at) VALUES (?, ?, ?, ?, ?)",
                    (
                        job_id,
                        server,
                        silence,
                        to_db_timestamp(now),
                        to_db_timestamp(now + self._length),
                    ),
                )
        except Exception as exc:
            logger.warning(
                "Installation %d: Alarme nicht stummgeschaltet (%s)", job_id, type(exc).__name__
            )
            return
        if self._audit is not None:
            target = f"{server}, Installation von {what}"
            self._audit.record(actor, "", "Wartung für Installation", target=target)

    def restarting(self, job_id: int) -> None:
        """Der Auftrag hat einen Neustart ausgelöst; vor dem Abschluss des Auftrags melden."""
        try:
            with self._db.transaction() as conn:
                conn.execute(
                    "UPDATE install_maintenance SET restart_at = ? WHERE job_id = ?",
                    (to_db_timestamp(self._now()), job_id),
                )
        except Exception as exc:
            logger.warning(
                "Installation %d: Neustart nicht vermerkt (%s)", job_id, type(exc).__name__
            )

    # -- Takt --------------------------------------------------------------------------------

    def run(self) -> int:
        """Ein Takt; liefert, wie viele Wartungen noch laufen."""
        now = self._now()
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT m.*, j.state, j.finished_at FROM install_maintenance m"
                " LEFT JOIN software_jobs j ON j.id = m.job_id ORDER BY m.job_id"
            ).fetchall()
        waiting = [row for row in rows if not self._expired(row, now)]
        done = [row for row in waiting if row["state"] not in ACTIVE_STATES]
        alerts: list[Alert] | None = None
        left = len(waiting)
        for row in done:
            since = self._quiet_since(row, now)
            if since is None:
                continue
            if now - since < HOLD:
                if alerts is None:
                    alerts = self._client.alerts()
                if any(_from_maintenance(alert, row) for alert in alerts):
                    continue
            if not self._client.silence_ended(row["silence"]):
                self._client.expire_silence(row["silence"])
            self._forget(row["job_id"])
            left -= 1
        return left

    def _expired(self, row: Row, now: datetime) -> bool:
        if now < from_db_timestamp(row["ends_at"]):
            return False
        self._forget(row["job_id"])
        return True

    def _quiet_since(self, row: Row, now: datetime) -> datetime | None:
        """Ab wann der Server wieder normal arbeiten sollte; None, solange er neu startet."""
        if row["restart_at"] is None:
            return from_db_timestamp(row["finished_at"]) if row["finished_at"] else now - HOLD
        if row["back_at"] is None:
            if not self._reachable(row["server"]):
                self._note(row["job_id"], "seen_down", 1)
                return None
            waited = now - from_db_timestamp(row["restart_at"])
            if row["seen_down"] or waited >= NEVER_DOWN:
                self._note(row["job_id"], "back_at", to_db_timestamp(now))
            return None
        back = from_db_timestamp(row["back_at"])
        return back if now - back >= SETTLE else None

    def _note(self, job_id: int, column: str, value: str | int) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                f"UPDATE install_maintenance SET {column} = ? WHERE job_id = ?",  # noqa: S608 - feste Namen oben
                (value, job_id),
            )

    def _forget(self, job_id: int) -> None:
        with self._db.transaction() as conn:
            conn.execute("DELETE FROM install_maintenance WHERE job_id = ?", (job_id,))


def _from_maintenance(alert: Alert, row: Row) -> bool:
    return (
        alert.labels.get(SERVER_LABEL, "") == row["server"]
        and alert.starts_at is not None
        and alert.starts_at >= from_db_timestamp(row["started_at"])
    )


def install_maintenance(
    settings: Settings, database: Database, audit: AuditLog | None
) -> InstallMaintenance | None:
    """None ohne Monitoring. Ob neue Aufträge stummschalten, sagt die Einstellung; der Takt läuft
    immer und räumt nach dem Abschalten auf."""
    if not settings.is_enabled(MONITORING_APP) or not settings.monitoring.enabled:
        return None
    return InstallMaintenance(
        database,
        AlertmanagerClient(settings.monitoring.alertmanager_url),
        timeout_minutes=settings.software.install_timeout_minutes,
        reachable=lambda server: answers(server, settings.inventory.port),
        audit=audit,
    )


async def run_install_maintenance(maintenance: InstallMaintenance, database: Database) -> None:
    """Alle 30 Sekunden; ein Fehler beendet den Takt nicht, der nächste holt ihn nach."""
    await run_periodic(
        JOB_INSTALL_MAINTENANCE,
        maintenance.run,
        interval=TICK_SECONDS,
        log=logger,
        database=database,
        summary=lambda left: f"{left} Wartungen laufen",
        expected=(BundleError,),
        expected_level=logging.DEBUG,
    )
