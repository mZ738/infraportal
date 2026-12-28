"""Abruf der Schwachstellen aus dem Security Center (seit 3.5.0), seit 3.14.0 zu festen Zeiten."""

from __future__ import annotations

import logging
import threading
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta, tzinfo

from .. import teamscope
from ..db import Database, utc_now
from ..jobs import JOB_VULNERABILITIES, record_job, run_if_due, run_periodic
from ..shared import keep
from .alerts import Announce, announce, notices
from .client import SOURCE_FIXED, SOURCE_OPEN, SecurityCenterClient, SecurityCenterError, Transport
from .config import VulnerabilitySettings
from .repository import NewCritical, VulnerabilityRepository

logger = logging.getLogger("infraportal.vulnerabilities")
TICK_SECONDS = 60


class VulnerabilitySync:
    """Ein Abruf zur Zeit; der alte Stand bleibt, wenn einer scheitert."""

    def __init__(
        self,
        database: Database,
        settings: VulnerabilitySettings,
        *,
        timezone: tzinfo = UTC,
        transport: Transport | None = None,
        announce: Announce | None = None,
    ) -> None:
        self._db = database
        self.settings = settings
        self._timezone = timezone
        self.repository = VulnerabilityRepository(database)
        self._client = SecurityCenterClient(settings, transport=transport)
        self._lock = keep(database.path, "vulnerabilities.lock", threading.Lock)
        self._announce = announce
        """Seit 3.72.0: stellt die Sammelmeldungen „neuer kritischer Fund“ zu; None ohne die
        persönlichen Benachrichtigungen (Anwendung Monitoring)."""

    @property
    def running(self) -> bool:
        return self._lock.locked()

    def due(self) -> bool:
        if not self.settings.enabled:
            return False
        runs = self.repository.runs(1)
        return not runs or self.slot_after(runs[0].started_at) <= utc_now()

    def slot_after(self, moment: datetime) -> datetime:
        """Die erste eingestellte Uhrzeit nach ``moment``. Ein Abruf von Hand verschiebt nichts."""
        local = moment.astimezone(self._timezone)
        slots = (
            datetime.combine(local.date() + timedelta(days=day), at, tzinfo=self._timezone)
            for day in (0, 1)
            for at in self.settings.fetch_times
        )
        # Über UTC vergleichen: Bei der Zeitumstellung zählt der Zeitpunkt, nicht die Wanduhr.
        return min(slot.astimezone(UTC) for slot in slots if slot.astimezone(UTC) > moment)

    def next_run(self) -> datetime | None:
        """Der nächste Abruf nach Plan; ``None``, wenn keiner eingerichtet ist."""
        if not self.settings.enabled:
            return None
        now = utc_now()
        runs = self.repository.runs(1)
        if not runs:
            return now
        return max(self.slot_after(runs[0].started_at), now)

    def check(self) -> tuple[bool, str]:
        """Probeabfrage für „Verbindung prüfen“: (in Ordnung, Meldung ohne Rohtext)."""
        if not self.settings.enabled:
            return False, "Adresse und Schlüssel sind nicht vollständig eingetragen."
        try:
            total = self._client.check()
        except SecurityCenterError as exc:
            return False, str(exc)
        return True, f"Verbindung in Ordnung: {total} offene Funde ab der gewählten Stufe."

    def run(self) -> tuple[bool, str]:
        """Ein Abruf: offene und behobene Funde holen und speichern. Läuft schon einer, wartet
        dieser Aufruf nicht."""
        if not self.settings.enabled:
            return False, "Der Abruf ist nicht eingerichtet."
        if not self._lock.acquire(blocking=False):
            return False, "Ein Abruf läuft schon."
        try:
            return self._run_locked()
        finally:
            self._lock.release()

    @teamscope.unrestricted()
    def _run_locked(self) -> tuple[bool, str]:
        """Der Abruf selbst. Die Sperre hält der Aufrufer, und er gibt sie auch frei."""
        started = utc_now()
        try:
            # Erst vollständig holen, dann speichern: Bricht der Abruf ab, bleibt der Stand.
            open_rows = list(self._client.fetch(SOURCE_OPEN))
            fixed_rows = list(self._client.fetch(SOURCE_FIXED))
            stored = self.repository.store(open_rows, fixed_rows, self.settings, now=started)
        except SecurityCenterError as exc:
            message = str(exc)
            self.repository.record_run(started, ok=False, message=message)
            record_job(self._db, JOB_VULNERABILITIES, ok=False, summary=message)
            logger.warning("Schwachstellen: Abruf gescheitert (%s)", message)
            return False, message
        except Exception as exc:
            # Nur der Typ: Die Meldung könnte Teile der Antwort tragen.
            message = f"Fehler beim Speichern ({type(exc).__name__})"
            self.repository.record_run(started, ok=False, message=message)
            record_job(self._db, JOB_VULNERABILITIES, ok=False, summary=message)
            logger.error("Schwachstellen: %s", message)
            return False, message
        summary = f"{stored.open_rows} offene, {stored.fixed_rows} behobene Funde"
        self.repository.record_run(
            started,
            ok=True,
            open_rows=stored.open_rows,
            fixed_rows=stored.fixed_rows,
            message=summary,
        )
        record_job(self._db, JOB_VULNERABILITIES, ok=True, summary=summary)
        logger.info("Schwachstellen: %s", summary)
        self._alert(stored.new_critical, started)
        return True, summary

    def _alert(self, found: Sequence[NewCritical], started: datetime) -> None:
        """Alarm „neuer kritischer Fund“ (seit 3.72.0): je Sachgebiet eine Sammelmeldung.

        Zugestellt wird in einem eigenen Thread: Der Abruf ist gespeichert und wartet weder auf
        einen Mailserver noch auf einen Webhook, und ein Fehler dort ändert sein Ergebnis nicht.
        """
        if self._announce is None or not found:
            return
        logger.info("Schwachstellen: %d neue kritische Funde", len(found))
        try:
            batch = notices(found, fetched=started.astimezone(self._timezone))
            threading.Thread(
                target=announce,
                args=(self._announce, batch),
                name="vulnerabilities-alert",
                daemon=True,
            ).start()
        except Exception as exc:  # Der Abruf ist gelungen; das bleibt so.
            logger.error("Schwachstellen: Alarm nicht gestartet (%s)", type(exc).__name__)

    def start_background(self) -> bool:
        """„Jetzt abrufen“: startet den Abruf in einem eigenen Thread und kehrt sofort zurück.
        False, wenn schon einer läuft oder nichts eingerichtet ist.

        Die Sperre nimmt schon dieser Aufruf: So meldet ein zweiter Klick sicher „läuft schon“,
        auch bevor der Thread angelaufen ist. Der Thread gibt sie am Ende frei."""
        if not self.settings.enabled or not self._lock.acquire(blocking=False):
            return False
        try:
            threading.Thread(target=self._background, name="vulnerabilities", daemon=True).start()
        except BaseException:
            self._lock.release()
            raise
        return True

    def _background(self) -> None:
        try:
            self._run_locked()
        except Exception as exc:  # Ein Fehler endet im Protokoll, nicht still im Thread.
            logger.error("Schwachstellen: Abruf von Hand (%s)", type(exc).__name__)
        finally:
            self._lock.release()


async def run_vulnerability_scheduler(sync: VulnerabilitySync) -> None:
    """Sieht jede Minute nach, ob eine der eingestellten Uhrzeiten erreicht ist."""
    await run_periodic(
        JOB_VULNERABILITIES,
        lambda: run_if_due(sync),
        interval=TICK_SECONDS,
        first_delay=120,
        log=logger,
    )
