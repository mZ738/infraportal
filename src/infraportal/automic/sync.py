"""Abruf der Läufe aus Automic (seit 3.40.0), alle paar Minuten im Hintergrund.

Erster Abruf: die letzten ``keep_days`` Tage nach Aktivierung, damit der Takt der Jobs gelernt
werden kann. Danach je Abruf zwei Abfragen: beendet seit dem letzten gelungenen Abruf (mit 10
Minuten Überlappung) und alles, was in den letzten 24 Stunden aktiviert wurde (laufende Läufe).
"""

from __future__ import annotations

import logging
import threading
from datetime import UTC, datetime, timedelta, tzinfo

from .. import teamscope
from ..db import Database, utc_now
from ..jobs import JOB_AUTOMIC, record_job, run_if_due, run_periodic
from ..shared import keep
from .client import AutomicClient, AutomicError, Transport
from .config import AutomicSettings
from .history import HistoryStore
from .repository import AutomicRepository

logger = logging.getLogger("infraportal.automic")
TICK_SECONDS = 30
OVERLAP = timedelta(minutes=10)
OPEN_WINDOW = timedelta(hours=24)
KIND_INITIAL, KIND_UPDATE = "initial", "update"


class AutomicSync:
    """Ein Abruf zur Zeit; scheitert er, bleibt der gespeicherte Stand."""

    def __init__(
        self,
        database: Database,
        settings: AutomicSettings,
        *,
        transport: Transport | None = None,
        zone: tzinfo = UTC,
    ) -> None:
        self._db = database
        self.settings = settings
        self.repository = AutomicRepository(database)
        self.history = HistoryStore(database, zone=zone)
        self.client = AutomicClient(settings, transport=transport)
        self._lock = keep(database.path, "automic.lock", threading.Lock)

    @property
    def running(self) -> bool:
        return self._lock.locked()

    def due(self, now: datetime | None = None) -> bool:
        if not self.settings.enabled or self.settings.interval_minutes <= 0:
            return False
        fetches = self.repository.fetches(1)
        moment = now or utc_now()
        return not fetches or (
            fetches[0].started_at + timedelta(minutes=self.settings.interval_minutes) <= moment
        )

    def check(self) -> tuple[bool, str]:
        """Probeabfrage für „Verbindung prüfen“: (in Ordnung, Meldung ohne Rohtext)."""
        if not self.settings.enabled:
            return False, "Adresse, Mandant und Token sind nicht vollständig eingetragen."
        try:
            total = self.client.check()
        except AutomicError as exc:
            return False, str(exc)
        if total is None:
            return True, "Verbindung in Ordnung."
        return True, f"Verbindung in Ordnung: Automic meldet {total} Läufe im Mandanten."

    def run(self, now: datetime | None = None) -> tuple[bool, str]:
        """Ein Abruf; läuft schon einer, wartet dieser Aufruf nicht."""
        if not self.settings.enabled:
            return False, "Der Abruf ist nicht eingerichtet."
        if not self._lock.acquire(blocking=False):
            return False, "Ein Abruf läuft schon."
        try:
            return self._run_locked(now)
        finally:
            self._lock.release()

    @teamscope.unrestricted()
    def _run_locked(self, now: datetime | None = None) -> tuple[bool, str]:
        """Der Abruf selbst. Die Sperre hält der Aufrufer, und er gibt sie auch frei."""
        started = now or utc_now()
        last = self.repository.last_success()
        kind = KIND_UPDATE if last is not None else KIND_INITIAL
        try:
            # Erst vollständig holen, dann speichern: Bricht der Abruf ab, bleibt der Stand.
            if last is None:
                runs = list(
                    self.client.runs(
                        "activation", started - timedelta(days=self.settings.keep_days), started
                    )
                )
            else:
                ended = list(self.client.runs("end", last.started_at - OVERLAP, started))
                active = list(self.client.runs("activation", started - OPEN_WINDOW, started))
                newest = {run.run_id: run for run in ended}
                newest.update({run.run_id: run for run in active})
                runs = list(newest.values())
            stored = self.repository.store(runs, now=started)
            self.history.record(runs, self.settings.types)
            self.repository.purge(started - timedelta(days=self.settings.keep_days))
            self.history.purge(started, self.settings.keep_days)
        except AutomicError as exc:
            message = str(exc)
            self.repository.record_fetch(
                started, ok=False, kind=kind, auth_failed=exc.auth, message=message
            )
            record_job(self._db, JOB_AUTOMIC, ok=False, summary=message)
            logger.warning("Automic: Abruf gescheitert (%s)", message)
            return False, message
        except Exception as exc:
            # Nur der Typ: Die Meldung könnte Teile der Antwort tragen.
            message = f"Fehler beim Speichern ({type(exc).__name__})"
            self.repository.record_fetch(started, ok=False, kind=kind, message=message)
            record_job(self._db, JOB_AUTOMIC, ok=False, summary=message)
            logger.error("Automic: %s", message)
            return False, message
        summary = f"{stored} Läufe gelesen" + (" (erster Abruf)" if kind == KIND_INITIAL else "")
        self.repository.record_fetch(started, ok=True, kind=kind, rows=stored, message=summary)
        record_job(self._db, JOB_AUTOMIC, ok=True, summary=summary)
        logger.info("Automic: %s", summary)
        return True, summary

    def start_background(self) -> bool:
        """„Jetzt abrufen“: startet den Abruf in einem eigenen Thread und kehrt sofort zurück.
        False, wenn schon einer läuft oder nichts eingerichtet ist.

        Die Sperre nimmt schon dieser Aufruf: So meldet ein zweiter Klick sicher „läuft schon“,
        auch bevor der Thread angelaufen ist. Der Thread gibt sie am Ende frei."""
        if not self.settings.enabled or not self._lock.acquire(blocking=False):
            return False
        try:
            threading.Thread(target=self._background, name="automic", daemon=True).start()
        except BaseException:
            self._lock.release()
            raise
        return True

    def _background(self) -> None:
        try:
            self._run_locked()
        except Exception as exc:  # Ein Fehler endet im Protokoll, nicht still im Thread.
            logger.error("Automic: Abruf von Hand (%s)", type(exc).__name__)
        finally:
            self._lock.release()


async def run_automic_scheduler(sync: AutomicSync) -> None:
    """Sieht alle 30 Sekunden nach, ob der nächste Abruf fällig ist."""
    await run_periodic(
        JOB_AUTOMIC,
        lambda: run_if_due(sync),
        interval=TICK_SECONDS,
        first_delay=60,
        log=logger,
    )
