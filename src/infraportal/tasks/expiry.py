"""Aufgaben aus Abläufen (docs/aufgaben.md).

Läuft ein Zertifikat, eine Lizenz oder ein Zugang ab, legt das Portal eine Aufgabe an und
erledigt sie selbst, sobald der Eintrag verlängert, ersetzt oder gelöscht ist.

- **Höchstens eine Aufgabe je Eintrag und Ablaufdatum:** ``task_expiry`` (Migration 129) hält je
  Art, Nummer und Ablaufdatum eine Zeile. Sie entsteht vor der Aufgabe (``made_at`` leer) und
  bleibt, wenn ein Mensch die Aufgabe erledigt oder löscht. Ein neues Ablaufdatum ist ein neuer
  Schlüssel und darf wieder eine Aufgabe auslösen.
- **Zuweisung:** an die zuständige Person, wenn sie im Sachgebiet des Eintrags wählbar ist
  (``Person.selectable_in``, dieselbe Regel wie im Formular), sonst an eine Vertretung, für
  die dasselbe gilt; sonst bleibt die Aufgabe ohne verantwortliche Person im Sachgebiet.
  Die Tagesübersicht nennt sie der Person unter „Neu
  zugewiesen“; eine Sofortnachricht gibt es nicht.
- **Selbst erledigen:** nur Aufgaben, die noch nicht erledigt sind. Was ein Mensch erledigt
  hat, bleibt, wie es ist.

Diese Anwendung kennt Zertifikate und Lizenzen nicht: ``web/expiry_tasks.py`` gibt die Quellen
mit (``expirytasks.Source``). Ohne die Anwendung Aufgaben entsteht nichts.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from zoneinfo import ZoneInfo

from ..config import TASKS_APP
from ..db import Database, to_db_timestamp, utc_now
from ..expirytasks import (
    KIND_PLURALS,
    KIND_RULES,
    KIND_TITLES,
    Candidate,
    Current,
    ExpiryTaskSettings,
    Source,
)
from ..jobs import JOB_EXPIRY_TASKS, last_runs, record_job, run_periodic
from ..shared import keep
from ..team_term import TERM
from .models import FIELD_AUTO, MAX_DESCRIPTION, MAX_TITLE, STATUS_DONE, Person, TaskInput
from .repository import TaskRepository

logger = logging.getLogger(__name__)

ACTOR = "Portal (Ablauf)"
"""Steht als „Angelegt von“ und im Verlauf der Aufgabe sowie im Änderungsprotokoll."""
CHECK_SECONDS = 3600
START_SECONDS = 150
FOOTER = (
    "Diese Aufgabe hat das Portal angelegt. Es erledigt sie selbst, sobald der Eintrag"
    " verlängert, ersetzt oder gelöscht ist."
)

FOOTER_OCCASION = (
    "Diese Aufgabe hat das Portal angelegt. Es erledigt sie selbst, sobald nichts mehr zu tun ist."
)

Audit = Callable[[str, str], None]
"""(Aktion, Ziel) ins Änderungsprotokoll, Akteur ist ``ACTOR``."""


@dataclass(frozen=True)
class Result:
    created: int = 0
    closed: int = 0
    unassigned: int = 0
    """Von ``created``: ohne verantwortliche Person angelegt."""
    without_team: int = 0
    """Fällige Einträge ohne Sachgebiet; für sie entsteht keine Aufgabe."""
    off: tuple[str, ...] = ()
    """Arten, deren Schalter aus ist: Für sie entsteht nichts (erledigt wird trotzdem)."""

    @property
    def summary(self) -> str:
        text = f"{self.created} angelegt"
        if self.unassigned:
            text += f" (davon {self.unassigned} ohne verantwortliche Person)"
        text += f", {self.closed} erledigt"
        if self.without_team:
            text += f", {self.without_team} ohne {TERM.one} übersprungen"
        if self.off:
            text += f"; ausgeschaltet: {', '.join(self.off)} (Verwaltung → Aufgaben)"
        return text

    def plus(self, other: Result) -> Result:
        return Result(
            self.created + other.created,
            self.closed + other.closed,
            self.unassigned + other.unassigned,
            self.without_team + other.without_team,
            self.off + other.off,
        )


def _day(value: date) -> str:
    return value.strftime("%d.%m.%Y")


def pick_assignee(candidate: Candidate, people: Sequence[Person]) -> tuple[Person | None, bool]:
    """Die zuständige Person, wenn sie im Sachgebiet wählbar ist, und ob sie nur vertritt.

    Erst die Benutzer aus ``owner_ids`` in ihrer Reihenfolge, dann die Namen aus
    ``owner_names``: Ein Name zählt nur, wenn er genau einem Benutzer gehört (Benutzername oder
    Anzeigename, Groß- und Kleinschreibung egal). Ist niemand davon wählbar, die Vertretungen
    aus ``deputy_ids`` nach derselben Regel; sonst ``(None, False)``."""
    by_id = {person.id: person for person in people}

    def first(user_ids: Sequence[int]) -> Person | None:
        for user_id in user_ids:
            person = by_id.get(user_id)
            if person is not None and person.selectable_in(candidate.team):
                return person
        return None

    owner = first(candidate.owner_ids)
    if owner is not None:
        return owner, False
    for name in candidate.owner_names:
        wanted = " ".join(name.split()).casefold()
        if not wanted:
            continue
        found = [
            person
            for person in people
            if wanted in (person.username.casefold(), person.display_name.casefold())
        ]
        if len(found) == 1 and found[0].selectable_in(candidate.team):
            return found[0], False
    deputy = first(candidate.deputy_ids)
    return deputy, deputy is not None


def describe(candidate: Candidate, note: str = "") -> str:
    text = f"#{candidate.ref} {candidate.summary}"
    if candidate.lines:
        text += "\n\n" + "\n".join(candidate.lines)
    if note:
        text += "\n\n" + note
    footer = FOOTER_OCCASION if candidate.occasion else FOOTER
    room = MAX_DESCRIPTION - len(footer) - 2
    return text[:room].rstrip() + "\n\n" + footer


def _why(kind: str, row_day: date, current: Current | None) -> str | None:
    """Warum an der Aufgabe nichts mehr zu tun ist; None = sie bleibt offen."""
    name = KIND_TITLES[kind]
    if current is None:
        return f"{name} gelöscht"
    if current.ended:
        return f"{name} {current.ended}"
    if current.still_open:
        return None
    if current.expires_on == row_day:
        return None
    if current.expires_on is None:
        return f"{name} hat kein Ablaufdatum mehr"
    if current.expires_on > row_day:
        return f"{name} verlängert, neues Ablaufdatum {_day(current.expires_on)}"
    return f"Ablaufdatum geändert auf {_day(current.expires_on)}"


class ExpiryTasks:
    """Legt Aufgaben für ablaufende Einträge an und erledigt sie wieder."""

    def __init__(
        self,
        database: Database,
        tasks: TaskRepository,
        sources: Sequence[Source],
        settings: ExpiryTaskSettings,
        zone: ZoneInfo,
        audit: Audit | None = None,
    ) -> None:
        self._db = database
        self._tasks = tasks
        self._sources = tuple(sources)
        self._settings = settings
        self._zone = zone
        self._audit = audit
        # Je Datenbank eine Sperre im Prozess: Nach dem Neuaufbau der Anwendung gibt es kurz
        # zwei Objekte. Zwischen Prozessen schützt der eindeutige Index von task_expiry.
        self._lock = keep(database.path, "tasks.expiry", threading.Lock)

    # -- wann --------------------------------------------------------------------------------

    def run_due(self, now: datetime | None = None) -> Result | None:
        """Einmal am Tag (Zeitzone des Portals); None, wenn heute schon ein Lauf gelang."""
        now = now or utc_now()
        today = now.astimezone(self._zone).date()
        last = last_runs(self._db).get(JOB_EXPIRY_TASKS)
        if last is not None and last.ok and last.finished_at.astimezone(self._zone).date() >= today:
            return None
        try:
            result = self.run(today, now)
        except Exception as exc:
            record_job(self._db, JOB_EXPIRY_TASKS, ok=False, summary=type(exc).__name__)
            raise
        record_job(self._db, JOB_EXPIRY_TASKS, ok=True, summary=f"{today}: {result.summary}")
        return result

    def run(self, today: date, now: datetime | None = None) -> Result:
        """Erst erledigen, was sich erledigt hat, dann anlegen, was fällig ist."""
        now = now or utc_now()
        result = Result()
        with self._lock:
            people = self._tasks.people(TASKS_APP)
            for source in self._sources:
                # Erledigt wird auch bei abgeschalteter Art: Die Aufgabe gibt es schon.
                result = result.plus(self._close(source, today, now))
                rule = self._settings.rule(source.kind)
                if rule.enabled:
                    result = result.plus(self._create(source, rule.days, people, today, now))
                elif source.kind != KIND_RULES:  # der Schalter liegt im Firewall-Management
                    result = result.plus(Result(off=(KIND_PLURALS[source.kind],)))
        return result

    # -- erledigen ---------------------------------------------------------------------------

    def _close(self, source: Source, today: date, now: datetime) -> Result:
        # Nur Zeilen, deren Aufgabe es noch gibt und die nicht erledigt ist: Was ein Mensch
        # erledigt oder gelöscht hat, bleibt, wie es ist.
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT e.object_id, e.expires_on, e.task_id FROM task_expiry e"
                " JOIN tasks t ON t.id = e.task_id"
                " WHERE e.kind = ? AND t.status <> ? ORDER BY e.id",
                (source.kind, STATUS_DONE),
            ).fetchall()
        if not rows:
            return Result()
        current = source.current(sorted({row["object_id"] for row in rows}))
        closed = 0
        for row in rows:
            state = current.get(row["object_id"])
            reason = _why(source.kind, date.fromisoformat(row["expires_on"]), state)
            if reason is not None and self._finish(row["task_id"], reason, today, now):
                closed += 1
        return Result(closed=closed)

    def _finish(self, task_id: int, reason: str, today: date, now: datetime) -> bool:
        task = self._tasks.get(task_id)
        if task is None or task.is_done:
            return False
        with self._db.transaction() as conn:
            self._tasks._event(conn, task.id, now, ACTOR, FIELD_AUTO, "", f"erledigt: {reason}")
        self._tasks.set_status(task, STATUS_DONE, "", actor=ACTOR, now=now, today=today)
        self._note(
            "Aufgabe: Status ändern",
            f"#{task.id}: {task.status_title} → Erledigt (automatisch: {reason})",
        )
        return True

    # -- anlegen -----------------------------------------------------------------------------

    def _create(
        self, source: Source, days: int, people: Sequence[Person], today: date, now: datetime
    ) -> Result:
        created = unassigned = without_team = 0
        for candidate in source.candidates(today, days):
            if not candidate.team.strip():
                without_team += 1
                continue
            if candidate.one_open and self._has_open(candidate):
                continue
            row_id = self._claim(candidate, now)
            if row_id is None:
                continue
            person, deputises = pick_assignee(candidate, people)
            hint = (
                f"Zugewiesen an die {candidate.deputy_title}: {candidate.owner_title} fehlt"
                f" oder ist im {TERM.one} nicht wählbar."
                if deputises
                else ""
            )
            task_id = self._tasks.create(
                TaskInput(
                    title=candidate.title[:MAX_TITLE],
                    team=candidate.team,
                    description=describe(candidate, hint),
                    assignee_id=person.id if person else None,
                    due_on=candidate.due_on,
                    tenants=candidate.tenants,
                ),
                actor=ACTOR,
                now=now,
                today=today,
            )
            if person is not None:
                role = candidate.deputy_title if deputises else candidate.owner_title
                who = f"zugewiesen an {person.label} ({role})"
            elif candidate.deputy_title:
                who = (
                    f"ohne verantwortliche Person: {candidate.owner_title} und"
                    f" {candidate.deputy_title} fehlen oder sind im {TERM.one} nicht wählbar"
                )
                unassigned += 1
            else:
                who = (
                    f"ohne verantwortliche Person: {candidate.owner_title} fehlt oder ist im"
                    f" {TERM.one} nicht wählbar"
                )
                unassigned += 1
            what = candidate.occasion or f"Ablauf am {_day(candidate.expires_on)}"
            note = f"angelegt: {what}, {who}"
            with self._db.transaction() as conn:
                conn.execute(
                    "UPDATE task_expiry SET task_id = ?, made_at = ? WHERE id = ?",
                    (task_id, to_db_timestamp(now), row_id),
                )
                self._tasks._event(conn, task_id, now, ACTOR, FIELD_AUTO, "", note)
            self._note(
                "Aufgabe anlegen",
                f"#{task_id} ({candidate.team}), automatisch:"
                f" {candidate.occasion or KIND_TITLES[candidate.kind] + ' läuft ab'}",
            )
            created += 1
        return Result(created=created, unassigned=unassigned, without_team=without_team)

    def _has_open(self, candidate: Candidate) -> bool:
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM task_expiry e JOIN tasks t ON t.id = e.task_id"
                " WHERE e.kind = ? AND e.object_id = ? AND t.status <> ? LIMIT 1",
                (candidate.kind, candidate.object_id, STATUS_DONE),
            ).fetchone()
        return row is not None

    def _claim(self, candidate: Candidate, now: datetime) -> int | None:
        """Merkt den Eintrag mit seinem Ablaufdatum vor; None, wenn es dazu schon eine Aufgabe
        gab. Eine nur vorgemerkte Zeile (Abbruch vor dem Anlegen) wird wieder aufgenommen."""
        key = (candidate.kind, candidate.object_id, candidate.expires_on.isoformat())
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO task_expiry (kind, object_id, expires_on, created_at)"
                " VALUES (?, ?, ?, ?)",
                (*key, to_db_timestamp(now)),
            )
            row = conn.execute(
                "SELECT id, made_at FROM task_expiry WHERE kind = ? AND object_id = ?"
                " AND expires_on = ?",
                key,
            ).fetchone()
        return row["id"] if row is not None and row["made_at"] is None else None

    def _note(self, action: str, target: str) -> None:
        if self._audit is not None:
            self._audit(action, target)


async def run_expiry_scheduler(job: ExpiryTasks) -> None:
    """Prüft stündlich, ob der Lauf des Tages noch aussteht; ein Fehler beendet den Takt nicht."""
    await run_periodic(
        JOB_EXPIRY_TASKS,
        job.run_due,
        interval=CHECK_SECONDS,
        first_delay=START_SECONDS,
        log=logger,
    )
