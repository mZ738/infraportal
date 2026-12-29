"""Abruf der automatischen Quellen (seit 3.41.0): Dienstkonten aus dem AD und das PAT der
Azure-DevOps-Anbindung. Alle paar Stunden im Hintergrund und auf Knopfdruck.

Scheitert eine Quelle, bleibt ihr gespeicherter Stand; nach ``failures_alert`` gescheiterten
Abrufen in Folge meldet das Monitoring. Beim PAT zählt eine Ablehnung durch die API nicht als
Fehler: Dann gilt der von Hand eingetragene Ablauf.
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timedelta, tzinfo

from .. import teamscope
from ..db import Database, utc_now
from ..integrations.azuredevops.config import AzureDevOpsConfig
from ..integrations.azuredevops.licensing import (
    STATE_ERROR,
    STATE_FOUND,
    Transport,
    organization,
    pat_expiry,
)
from ..jobs import JOB_LICENSES, record_job, run_if_due, run_periodic
from ..shared import keep
from .ad import AdAccounts, AdLockouts, AdSourceError, SearcherFactory, to_found
from .config import LicenseSettings
from .models import (
    CRED_TOKEN,
    DETAIL_BY_HAND,
    DETAIL_FROM_API,
    FETCH_LOCKOUT,
    SOURCE_AD,
    SOURCE_AZDO,
    Credential,
    FoundCredential,
)
from .repository import LicenseRepository

logger = logging.getLogger("infraportal.licenses")
TICK_SECONDS = 60
PAT_KEY = "pat"
PAT_NAME = "PAT der Azure-DevOps-Anbindung"


class LicenseSync:
    def __init__(
        self,
        database: Database,
        settings: LicenseSettings,
        *,
        timezone: tzinfo,
        searchers: SearcherFactory | None = None,
        azure_devops: AzureDevOpsConfig | None = None,
        transport: Transport | None = None,
        connections: tuple[tuple[str, str], ...] = (),
        home_domains: tuple[str, ...] = (),
    ) -> None:
        self._db = database
        self.settings = settings
        self._zone = timezone
        self.searchers = searchers
        """None: kein AD-Zugang eingerichtet."""
        self.azure_devops = azure_devops
        self.transport = transport
        self.connections = connections
        """(Anbindung, Kontoname) der Anbindungen des Portals, die ein AD-Konto nutzen."""
        self.home_domains = home_domains
        self.repository = LicenseRepository(database)
        self._lock = keep(database.path, "licenses.lock", threading.Lock)
        self._lockout_lock = keep(database.path, "licenses-lockout.lock", threading.Lock)
        self.lock_checked_at: datetime | None = None
        """Letzter Prüflauf auf Sperre in diesem Prozess (seit 3.42.0)."""
        self.lock_message = ""

    @property
    def running(self) -> bool:
        return self._lock.locked()

    @property
    def ad_connections(self) -> tuple[tuple[str, str], ...]:
        return self.connections if self.settings.ad_connections else ()

    @property
    def ad_ready(self) -> bool:
        return self.searchers is not None and (
            self.settings.ad_selected or bool(self.ad_connections)
        )

    @property
    def pat_from_api(self) -> bool:
        """Wird der Ablauf des PAT aus der API gelesen? Nur mit Schalter und Adresse von Azure
        DevOps Services; ein eigener Azure DevOps Server wird nie gefragt."""
        config = self.azure_devops
        return (
            self.settings.azdo_lookup
            and config is not None
            and organization(config.url) is not None
        )

    def expiry_editable(self, item: Credential) -> bool:
        """Ablauf des PAT im Eintrag pflegbar (seit 3.41.1), solange die API nicht gefragt wird."""
        return item.source == SOURCE_AZDO and not self.pat_from_api

    @property
    def configured(self) -> bool:
        """Gibt es überhaupt eine Quelle? Sonst tut der Abruf nichts."""
        return self.ad_ready or self.azure_devops is not None

    def due(self, now: datetime | None = None) -> bool:
        if not self.configured or self.settings.fetch_hours <= 0:
            return False
        last = self.repository.last_fetch()
        moment = now or utc_now()
        return last is None or last + timedelta(hours=self.settings.fetch_hours) <= moment

    def run(self, now: datetime | None = None) -> tuple[bool, str]:
        """Ein Abruf aller Quellen; läuft schon einer, wartet dieser Aufruf nicht."""
        if not self.configured:
            return False, "Keine Quelle eingerichtet (AD-Auswahl oder Azure-DevOps-Anbindung)."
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
        results = []
        if self.ad_ready:
            results.append(self._ad(started))
        results.append(self._pat(started))
        ok = all(result[0] for result in results)
        summary = "; ".join(result[1] for result in results)
        record_job(self._db, JOB_LICENSES, ok=ok, summary=summary)
        return ok, summary

    def _ad(self, started: datetime) -> tuple[bool, str]:
        if self.searchers is None:
            return False, "AD: kein AD-Zugang eingerichtet"
        try:
            accounts, notes = AdAccounts(self.searchers, self.settings).read(
                self.ad_connections, self.home_domains
            )
            found = to_found(accounts, self._zone)
            added, gone = self.repository.apply_source(SOURCE_AD, found, complete=True, now=started)
        except AdSourceError as exc:
            message = str(exc)
            self.repository.record_fetch(SOURCE_AD, started, ok=False, message=message)
            logger.warning("Lizenzen und Zugänge: AD gescheitert (%s)", message)
            return False, f"AD: {message}"
        except Exception as exc:
            # Nur der Typ: Die Meldung könnte Teile der Antwort tragen.
            message = f"Fehler beim Lesen oder Speichern ({type(exc).__name__})"
            self.repository.record_fetch(SOURCE_AD, started, ok=False, message=message)
            logger.error("Lizenzen und Zugänge: AD %s", message)
            return False, f"AD: {message}"
        parts = [f"{len(found)} Dienstkonten", f"{added} neu"]
        if gone:
            parts.append(f"{gone} nicht mehr gefunden")
        message = ", ".join(parts) + ("; " + "; ".join(notes) if notes else "")
        self.repository.record_fetch(SOURCE_AD, started, ok=True, rows=len(found), message=message)
        logger.info("Lizenzen und Zugänge: AD %s", message)
        return True, f"AD: {message}"

    def _pat(self, started: datetime) -> tuple[bool, str]:
        config = self.azure_devops
        if config is None:
            # Anbindung weg: Ein früher angelegter Eintrag gilt als nicht mehr gefunden.
            self.repository.apply_source(SOURCE_AZDO, [], complete=True, now=started)
            return True, "Azure DevOps: keine Anbindung"
        manual = self.settings.azdo_pat_expires
        ok = True
        if self.settings.azdo_lookup:
            result = pat_expiry(config, transport=self.transport)
            ok = result.state != STATE_ERROR
            message = result.message
        else:
            result = None
            message = "Abfrage der API ausgeschaltet"
        if result is not None and result.state == STATE_FOUND and result.valid_to is not None:
            expires = result.valid_to.astimezone(self._zone).date()
            detail = DETAIL_FROM_API
        elif manual is not None:
            expires = manual
            detail = f"{DETAIL_BY_HAND}; {message}"
        else:
            expires = None
            detail = f"Ablauf unbekannt: {message}"
        self.repository.apply_source(
            SOURCE_AZDO,
            [
                FoundCredential(
                    source=SOURCE_AZDO,
                    source_key=PAT_KEY,
                    name=PAT_NAME,
                    kind=CRED_TOKEN,
                    service="Azure DevOps",
                    expires_on=expires,
                    detail=detail,
                )
            ],
            complete=True,
            now=started,
        )
        self.repository.record_fetch(SOURCE_AZDO, started, ok=ok, rows=1, message=detail)
        return ok, f"Azure DevOps: {detail}"

    # -- Sperre der AD-Konten (seit 3.42.0) ------------------------------------------------

    def lock_due(self, now: datetime | None = None) -> bool:
        if self.searchers is None or self.settings.lockout_minutes <= 0:
            return False
        if self.lock_checked_at is None:
            return True
        moment = now or utc_now()
        return self.lock_checked_at + timedelta(minutes=self.settings.lockout_minutes) <= moment

    def check_locks(self, now: datetime | None = None) -> tuple[bool, str]:
        """Kurzer Prüflauf: Sperre der bekannten AD-Konten lesen und speichern.

        Eingetragen unter Abrufe (Quelle ``adlock``) werden nur Fehler und die erste gelungene
        Prüfung danach; so zählt der Alarm „ZugangQuelleScheitert“ auch diesen Lauf, ohne dass alle
        paar Minuten eine Zeile entsteht.
        """
        started = now or utc_now()
        if self.searchers is None:
            return False, "kein AD-Zugang eingerichtet"
        if not self._lockout_lock.acquire(blocking=False):
            return False, "Eine Prüfung läuft schon."
        try:
            self.lock_checked_at = started
            targets = self.repository.lock_targets()
            if not targets:
                self.lock_message = "keine AD-Konten bekannt"
                return True, self.lock_message
            failing = self.repository.failures_in_a_row().get(FETCH_LOCKOUT, 0) > 0
            try:
                states, notes = AdLockouts(self.searchers, self.settings).read(targets, started)
                newly, released = self.repository.set_lock_states(states, started)
            except AdSourceError as exc:
                message = str(exc)
                self.lock_message = f"gescheitert: {message}"
                self.repository.record_fetch(FETCH_LOCKOUT, started, ok=False, message=message)
                logger.warning("Lizenzen und Zugänge: Prüfung auf Sperre gescheitert (%s)", message)
                return False, message
            except Exception as exc:
                message = f"Fehler beim Lesen oder Speichern ({type(exc).__name__})"
                self.lock_message = f"gescheitert: {message}"
                self.repository.record_fetch(FETCH_LOCKOUT, started, ok=False, message=message)
                logger.error("Lizenzen und Zugänge: Prüfung auf Sperre %s", message)
                return False, message
            locked = sum(1 for value, _ in states.values() if value)
            parts = [f"{len(states)} Konten geprüft", f"{locked} gesperrt"]
            if newly:
                parts.append(f"{len(newly)} neu gesperrt")
            if released:
                parts.append(f"{len(released)} entsperrt")
            message = ", ".join(parts) + ("; " + "; ".join(notes) if notes else "")
            self.lock_message = message
            if failing:
                self.repository.record_fetch(
                    FETCH_LOCKOUT, started, ok=True, rows=len(states), message=message
                )
            if newly or released:
                logger.info("Lizenzen und Zugänge: Sperre %s", message)
            return True, message
        finally:
            self._lockout_lock.release()

    def prune_history(self, now: datetime | None = None) -> int:
        """Verlauf der Nutzung nach LICENSES_HISTORY_DAYS kürzen (seit 3.42.0; 0 = nie)."""
        return self.repository.prune_usage_history(self.settings.history_days, now)

    def start_background(self) -> bool:
        """„Jetzt abrufen“: startet den Abruf in einem eigenen Thread und kehrt sofort zurück.
        False, wenn schon einer läuft oder keine Quelle eingerichtet ist.

        Die Sperre nimmt schon dieser Aufruf: So meldet ein zweiter Klick sicher „läuft schon“,
        auch bevor der Thread angelaufen ist. Der Thread gibt sie am Ende frei."""
        if not self.configured or not self._lock.acquire(blocking=False):
            return False
        try:
            threading.Thread(target=self._background, name="licenses", daemon=True).start()
        except BaseException:
            self._lock.release()
            raise
        return True

    def _background(self) -> None:
        try:
            self._run_locked()
        except Exception as exc:  # Ein Fehler endet im Protokoll, nicht still im Thread.
            logger.error("Lizenzen und Zugänge: Abruf von Hand (%s)", type(exc).__name__)
        finally:
            self._lock.release()


async def run_license_scheduler(sync: LicenseSync) -> None:
    """Sieht jede Minute nach, ob der nächste Abruf fällig ist."""
    # Negativ statt 0: time.monotonic() zählt auf manchen Systemen ab dem Start des Rechners.
    pruned_at = -3600.0

    def tick() -> None:
        nonlocal pruned_at
        run_if_due(sync)
        # Seit 3.42.0: Sperre der bekannten AD-Konten, eigener kurzer Takt.
        if sync.lock_due():
            sync.check_locks()
        # Seit 3.42.0: den Verlauf der Nutzung einmal je Stunde kürzen (nur mit Grenze).
        if time.monotonic() - pruned_at >= 3600:
            pruned_at = time.monotonic()
            sync.prune_history()

    await run_periodic(JOB_LICENSES, tick, interval=TICK_SECONDS, first_delay=90, log=logger)
