"""Dokumentation: Prüfung der Dokumente („geprüft bis“) und die Aufgabe dazu.

„Geprüft bis“ ist Pflicht. 14 Tage vor dem Datum bekommt die
zuständige Person eine Aufgabe in der Anwendung Aufgaben, fällig am Datum. Diese Anwendung kennt
die Aufgaben nicht: ``web/apps.py`` gibt eine Brücke mit. Ohne die Anwendung Aufgaben entsteht
nichts; die fälligen Dokumente stehen dann nur in der Pflegeliste.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Protocol

from ..db import Database
from ..jobs import JOB_DOCS_REVIEW, run_periodic
from ..shared import keep
from .codewatch import CodeWatch
from .repository import DEFAULT_REVIEW_MONTHS, REMIND_DAYS, Doc, DocRepository, add_months

logger = logging.getLogger(__name__)

CHECK_SECONDS = 3600


@dataclass(frozen=True)
class ReviewTask:
    doc_id: int
    title: str
    team: str
    owner_id: int
    due_on: date
    start_on: date


class TaskBridge(Protocol):
    def create(self, wanted: ReviewTask) -> int: ...

    def finish(self, task_id: int, by: str) -> None:
        """Erledigt die Aufgabe, wenn es sie noch gibt und sie offen ist."""
        ...


class ReviewService:
    def __init__(
        self, docs: DocRepository, bridge: TaskBridge | None, code: CodeWatch | None = None
    ) -> None:
        """``code`` überwacht die Dateien im Git, auf die Dokumente verweisen."""
        self._docs = docs
        self._code = code
        self._bridge = bridge
        # Je Datenbank eine Sperre im Prozess: Zeitplan und Seiten rufen remind() zugleich,
        # und nach dem Neuaufbau der Anwendung gibt es kurz zwei Objekte.
        self._remind_lock = keep(docs._db.path, "docs.remind", threading.Lock)

    @property
    def with_tasks(self) -> bool:
        return self._bridge is not None

    def months(self, folder: tuple[str, ...]) -> int:
        return self._docs.folder_settings(folder).review_months or DEFAULT_REVIEW_MONTHS

    def proposal(self, folder: tuple[str, ...], today: date) -> date:
        """Vorschlag für „geprüft bis“: heute plus den Abstand des Ordners."""
        return add_months(today, self.months(folder))

    def remind(self, today: date) -> int:
        """Legt die fälligen Aufgaben an; liefert, wie viele.

        Lesen, Anlegen und Merken sind drei Schritte. Ein zweiter Aufruf wartet deshalb, bis der
        erste fertig ist: Sonst sähe er das Dokument noch ohne Aufgabe und legte eine zweite an.
        Unter der Sperre liegen nur Schritte in der Datenbank, kein Aufruf ins Netz."""
        if self._bridge is None:
            return 0
        made = 0
        with self._remind_lock:
            for doc in self._docs.reminders(today + timedelta(days=REMIND_DAYS)):
                if doc.owner_id is None or doc.review_until is None:
                    continue
                task_id = self._bridge.create(
                    ReviewTask(
                        doc.id,
                        doc.title,
                        doc.team,
                        doc.owner_id,
                        doc.review_until,
                        doc.review_until - timedelta(days=REMIND_DAYS),
                    )
                )
                self._docs.note_task(doc.id, task_id)
                made += 1
        return made

    def assign(
        self,
        doc_ids: Sequence[int],
        owner_id: int,
        until: date,
        *,
        by: str,
        today: date,
        now: datetime,
        confirming: bool = False,
    ) -> None:
        """``confirming``: Gleich danach folgt :meth:`confirm`; eine Aufgabe zu geänderten
        Dateien wäre im selben Augenblick erledigt."""
        for task_id in self._docs.assign(doc_ids, owner_id, until, now):
            self._finish(task_id, by)
        self.remind(today)
        if self._code is not None and not confirming:
            self._code.check(today, now)

    def confirm(self, doc: Doc, until: date | None, *, by: str, today: date, now: datetime) -> None:
        """„Als geprüft bestätigen“; mit ``until`` beginnt die nächste Frist."""
        old = self._docs.confirm(doc.id, by, until, now)
        if old is not None:
            self._finish(old, by)
        if self._code is not None:
            self._code.confirm([doc.id], by)
        self.remind(today)

    def _finish(self, task_id: int, by: str) -> None:
        if self._bridge is not None:
            self._bridge.finish(task_id, by)


async def run_review_scheduler(job: Callable[[], int], database: Database | None = None) -> None:
    """Stündlich: Freigabe abgleichen und fällige Aufgaben anlegen, auch wenn niemand die
    Anwendung öffnet. Mit ``database`` steht der Lauf auf der Seite Info."""
    await run_periodic(
        JOB_DOCS_REVIEW,
        job,
        interval=CHECK_SECONDS,
        first_delay=120,
        log=logger,
        database=database,
        summary=lambda made: f"{made} Aufgaben zur Prüfung angelegt",
    )
