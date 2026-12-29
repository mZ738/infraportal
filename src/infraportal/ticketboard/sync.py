"""Abruf der Ticket-Übersicht aus Azure DevOps: von Hand und regelmäßig im Hintergrund."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from datetime import datetime, timedelta, tzinfo
from typing import Protocol

from .. import teamscope
from ..db import Database, utc_now
from ..integrations.azuredevops.client import AzureDevOpsError
from ..jobs import JOB_TICKETBOARD, last_runs, record_job, run_if_due, run_periodic
from ..shared import keep
from .collect import collect
from .config import BoardSettings
from .leadtime import LeadRepository
from .repository import BoardRepository, DayCount
from .states import StateRepository
from .tickets import BASE_FIELDS, Ticket, build_wiql, parse_ticket, rate

logger = logging.getLogger("infraportal.ticketboard")
TICK_SECONDS = 60
MAX_TICKETS = 20000
"""Mehr liefert eine Abfrage von Azure DevOps ohnehin nicht."""


class BoardClient(Protocol):
    def project_names(self) -> list[str]: ...

    def field_names(self) -> set[str]: ...

    def query_ids(self, wiql: str, top: int | None = None) -> list[int]: ...

    def work_item_types(self, project: str) -> list[str]: ...

    def type_states(self, project: str, work_item_type: str) -> list[tuple[str, str]]: ...

    def work_item_fields(self, ids: list[int], fields: list[str]) -> list[dict[str, object]]: ...

    def identities(self, identity_ids: list[str]) -> dict[str, dict[str, object]]: ...


class BoardSync:
    def __init__(
        self,
        client: BoardClient,
        repository: BoardRepository,
        settings: BoardSettings,
        database: Database,
        *,
        due_field: str,
        zone: tzinfo,
        now: Callable[[], datetime] = utc_now,
    ) -> None:
        self._client = client
        self._repository = repository
        self._settings = settings
        self._database = database
        self._due_field = due_field
        self._zone = zone
        self._now = now
        self._lock = keep(database.path, "ticketboard.lock", threading.Lock)
        self.due_known = bool(due_field)
        """Nach dem ersten Lauf: Gibt es das eingestellte Terminfeld in der Sammlung?"""

    def due(self) -> bool:
        minutes = self._settings.interval_minutes
        if minutes <= 0:
            return False
        last = last_runs(self._database).get(JOB_TICKETBOARD)
        return last is None or self._now() - last.finished_at >= timedelta(minutes=minutes)

    @property
    def running(self) -> bool:
        return self._lock.locked()

    def run(self) -> tuple[bool, str]:
        """Liest den Stand neu. Liefert (in Ordnung?, Satz für die Seite); läuft schon ein
        Abruf, wartet dieser Aufruf nicht."""
        if not self._lock.acquire(blocking=False):
            return False, "Ein Abruf läuft bereits."
        try:
            return self._run_locked()
        finally:
            self._lock.release()

    def start_background(self) -> bool:
        """„Jetzt abrufen“: startet den Abruf in einem eigenen Thread und kehrt sofort zurück.
        False, wenn schon einer läuft.

        Die Sperre nimmt schon dieser Aufruf: So meldet ein zweiter Klick sicher „läuft schon“,
        auch bevor der Thread angelaufen ist. Der Thread gibt sie am Ende frei."""
        if not self._lock.acquire(blocking=False):
            return False
        try:
            threading.Thread(target=self._background, name="ticketboard", daemon=True).start()
        except BaseException:
            self._lock.release()
            raise
        return True

    def _background(self) -> None:
        try:
            self._run_locked()
        except Exception as exc:  # Ein Fehler endet im Protokoll, nicht still im Thread.
            logger.error("Ticket-Übersicht: Abruf von Hand (%s)", type(exc).__name__)
        finally:
            self._lock.release()

    @teamscope.unrestricted()
    def _run_locked(self) -> tuple[bool, str]:
        try:
            summary = self._fetch()
        except AzureDevOpsError as exc:
            # Die Meldung des Clients enthält keine Zugangsdaten (azuredevops/client.py).
            record_job(self._database, JOB_TICKETBOARD, ok=False, summary=str(exc))
            logger.warning("Ticket-Übersicht: Abruf gescheitert (%s)", exc)
            return False, str(exc)
        record_job(self._database, JOB_TICKETBOARD, ok=True, summary=summary)
        return True, summary

    def _fetch(self) -> str:
        settings = self._settings
        projects: list[str] = []
        if settings.projects:
            projects = [n for n in self._client.project_names() if settings.wants_project(n)]
            if not projects:
                raise AzureDevOpsError(
                    "Kein Projekt passt auf die eingestellten Namensteile "
                    "(oder das Zugriffstoken sieht keins davon)."
                )
        known = self._client.field_names()
        notes: list[str] = []
        due_field = self._due_field if self._due_field in known else ""
        if self._due_field and not due_field:
            notes.append(f"Terminfeld {self._due_field} gibt es in der Sammlung nicht")
        self.due_known = bool(due_field)
        fields: list[str] = list(BASE_FIELDS)
        if settings.priority_field in known:
            fields.append(settings.priority_field)
        else:
            notes.append(f"Prioritätsfeld {settings.priority_field} gibt es in der Sammlung nicht")
        if due_field:
            fields.append(due_field)
        ids = self._client.query_ids(build_wiql(projects, settings, due_field))[:MAX_TICKETS]
        tickets: list[Ticket] = []
        for item in self._client.work_item_fields(ids, fields):
            ticket = parse_ticket(item, settings, due_field, self._zone)
            if ticket is not None:
                tickets.append(ticket)
        self._repository.replace(tickets)
        today = self._now().astimezone(self._zone).date()
        per_project: dict[str, list[int]] = {}
        shown = 0
        for ticket in tickets:
            rated = rate(ticket, settings, bool(due_field), today, self._zone)
            if not rated.relevant:
                continue
            shown += 1
            numbers = per_project.setdefault(ticket.project, [0, 0, 0])
            numbers[0] += rated.stale
            numbers[1] += rated.due_passed
            numbers[2] += not ticket.assigned
        self._repository.record_counts(
            today, [DayCount(today, name, *numbers) for name, numbers in per_project.items()]
        )
        # Bestand je Status und Projekt, Durchlaufzeit und Alter; die Zustände liest es aus
        # Azure DevOps.
        # Ohne eingestellte Projekte zählen alle, die das Zugriffstoken sieht.
        collect(
            self._client,
            StateRepository(self._database),
            LeadRepository(self._database),
            projects or self._client.project_names(),
            settings,
            known,
            today,
            self._zone,
            notes.append,
        )
        text = f"{shown} Tickets in {len(per_project)} Projekten"
        return text + ("; " + "; ".join(notes) if notes else "")


async def run_board_scheduler(sync: BoardSync) -> None:
    """Sieht jede Minute nach, ob der eingestellte Abstand seit dem letzten Abruf vorbei ist."""
    await run_periodic(
        JOB_TICKETBOARD,
        lambda: run_if_due(sync),
        interval=TICK_SECONDS,
        first_delay=90,
        log=logger,
    )
