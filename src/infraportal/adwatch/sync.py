"""Prüfung der beobachteten AD-Gruppen: von Hand und regelmäßig im Hintergrund."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Protocol

from .. import teamscope
from ..db import Database, utc_now
from ..integrations.ldap.directory import AdGroup, AdUser, DirectoryError
from ..jobs import JOB_ADWATCH, last_runs, record_job, run_if_due, run_periodic
from ..shared import keep
from .config import WatchSettings
from .repository import WatchRepository

logger = logging.getLogger("infraportal.adwatch")
TICK_SECONDS = 60


class WatchDirectory(Protocol):
    def find_group(self, name: str, domain: str) -> AdGroup | None: ...

    def members(self, group: str, domain: str) -> list[AdUser]: ...


class WatchSync:
    def __init__(
        self,
        directory: WatchDirectory,
        repository: WatchRepository,
        settings: WatchSettings,
        database: Database,
        *,
        now: Callable[[], datetime] = utc_now,
    ) -> None:
        self._directory = directory
        self._repository = repository
        self._settings = settings
        self._database = database
        self._now = now
        self._lock = keep(database.path, "adwatch.lock", threading.Lock)

    def due(self) -> bool:
        minutes = self._settings.interval_minutes
        if minutes <= 0 or not self._settings.groups:
            return False
        last = last_runs(self._database).get(JOB_ADWATCH)
        return last is None or self._now() - last.finished_at >= timedelta(minutes=minutes)

    @property
    def running(self) -> bool:
        return self._lock.locked()

    def run(self) -> tuple[bool, str]:
        """Prüft alle Gruppen. Liefert (alle gelungen?, Satz für die Seite); läuft schon eine
        Prüfung, wartet dieser Aufruf nicht."""
        if not self._lock.acquire(blocking=False):
            return False, "Eine Prüfung läuft bereits."
        try:
            return self._run_locked()
        finally:
            self._lock.release()

    def start_background(self) -> bool:
        """„Jetzt prüfen“: startet die Prüfung in einem eigenen Thread und kehrt sofort zurück.
        False, wenn schon eine läuft.

        Die Sperre nimmt schon dieser Aufruf: So meldet ein zweiter Klick sicher „läuft schon“,
        auch bevor der Thread angelaufen ist. Der Thread gibt sie am Ende frei."""
        if not self._lock.acquire(blocking=False):
            return False
        try:
            threading.Thread(target=self._background, name="adwatch", daemon=True).start()
        except BaseException:
            self._lock.release()
            raise
        return True

    def _background(self) -> None:
        try:
            self._run_locked()
        except Exception as exc:  # Ein Fehler endet im Protokoll, nicht still im Thread.
            logger.error("AD-Gruppen-Wächter: Prüfung von Hand (%s)", type(exc).__name__)
        finally:
            self._lock.release()

    @teamscope.unrestricted()
    def _run_locked(self) -> tuple[bool, str]:
        ok, summary = self._check()
        record_job(self._database, JOB_ADWATCH, ok=ok, summary=summary)
        return ok, summary

    def _check(self) -> tuple[bool, str]:
        settings = self._settings
        self._repository.set_groups(settings.groups)
        now = self._now()
        failed = added = removed = 0
        groups = self._repository.groups()
        for group in groups:
            try:
                found = self._directory.find_group(group.name, group.domain)
                if found is None:
                    self._repository.mark_error(group.id, "Gruppe im AD nicht gefunden.", now)
                    failed += 1
                    continue
                members = self._directory.members(found.name, group.domain)
            except DirectoryError as exc:
                # Die Meldung des Verzeichnisses ist für die Anzeige gemacht (directory.py).
                self._repository.mark_error(group.id, str(exc), now)
                failed += 1
                continue
            if not settings.nested:
                members = [user for user in members if not user.via]
            plus, minus = self._repository.apply(group.id, found.name, members, now)
            added += plus
            removed += minus
        self._repository.purge(now - timedelta(days=settings.keep_days))
        text = f"{len(groups)} Gruppen geprüft, {added} hinzugekommen, {removed} entfernt"
        if failed:
            text += f", {failed} nicht prüfbar"
            logger.warning(
                "AD-Gruppen-Wächter: %d von %d Gruppen nicht prüfbar", failed, len(groups)
            )
        return failed == 0, text


async def run_watch_scheduler(sync: WatchSync) -> None:
    """Sieht jede Minute nach, ob der eingestellte Abstand seit der letzten Prüfung vorbei ist."""
    await run_periodic(
        JOB_ADWATCH,
        lambda: run_if_due(sync),
        interval=TICK_SECONDS,
        first_delay=150,
        log=logger,
    )
