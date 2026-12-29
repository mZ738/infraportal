"""Benachrichtigungen der Anwendung Aufgaben (seit 3.47.0, Stufe 2, docs/aufgaben.md).

- **Tagesübersicht** an Werktagen (Montag bis Freitag) ab der eingestellten Uhrzeit
  (``TASKS_DAILY_TIME``, Zeitzone des Portals): je Person **eine** Nachricht mit „Überfällig“,
  „Heute fällig“, „Neu zugewiesen“ und „Neue Kommentare“ (beide seit der letzten Übersicht),
  dazu „Ich wirke mit“ für Aufgaben, an denen die Person mitwirkt (überfällig, heute fällig,
  neu eingetragen). Ist nichts zu melden, geht nichts raus. Scheitert der Versand, versucht das
  Portal es am selben Tag alle ``RETRY_MINUTES`` erneut. Läuft das Portal an einem Tag gar
  nicht, entfällt er.
- **Tickets in der Tagesübersicht** (seit 4.9.0): Wer es unter Mein
  Konto → Benachrichtigungen einschaltet, bekommt in derselben Nachricht seine eigenen Tickets
  aus Azure DevOps, soweit sie einen Anlass haben: überfällige unter „Überfällig“, heute fällige
  unter „Heute fällig“, die übrigen liegengebliebenen unter „Liegengebliebene Tickets“. Ein
  Ticket steht nur einmal. Gerechnet wird wie auf „Meine Aufgaben“ (``due.own_rows``). Ein
  Ticket allein reicht als Anlass für die Nachricht. Gelesen wird vor dem Versand für alle
  Empfänger nebeneinander und höchstens ``TICKET_WAIT_SECONDS`` lang; was bis dahin fehlt oder
  scheitert, fehlt in der Übersicht, und sie sagt es in einem Satz. Allein deswegen geht keine
  Nachricht raus. Ohne eigenes Zugriffstoken fragt das Portal nicht und sagt nichts.
- **Sofortnachricht**, wenn jemand anderes einem eine Aufgabe zuweist, einen als
  Mitwirkenden einträgt oder in einem Kommentar mit „@“ erwähnt (ohne dessen Text); nicht,
  wenn man es selbst tut. Sie geht nach der Antwort raus und
  darf die Anfrage nie stören.

Wohin, entscheidet die Anwendung Monitoring (persönliche Ziele, Standardziel). Diese Anwendung
kennt sie nicht: ``web/apps.py`` gibt ``send`` und ``targets`` mit.
Auch Azure DevOps kennt sie nicht: Die Tickets liefert ``own_tickets`` (``tasklinks.py``).
Ohne Monitoring gibt es kein ``send`` und damit nichts zu verschicken.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from collections.abc import Callable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from ..config import TASKS_APP
from ..db import Database, from_db_timestamp, to_db_timestamp, utc_now
from ..jobs import JOB_TASKS_DAILY, record_job, run_periodic
from ..shared import keep
from ..tasklinks import OWN_FAILED, OWN_MISSING, OwnTickets
from ..team_term import TERM
from .due import OwnRow, own_rows
from .models import Person, Task
from .repository import TaskRepository

logger = logging.getLogger(__name__)

RETRY_MINUTES = 30
KEEP_DAYS = 90
CHECK_SECONDS = 60
MAX_LINES = 50
"""Höchstens so viele Zeilen je Abschnitt; der Rest steht als Zahl darunter."""
LOOKBACK_DAYS = 7
"""„Seit der letzten Übersicht“ reicht höchstens so weit zurück (z. B. nach langem Abschalten)."""
WEEKDAYS = ("Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag")

KIND_DAILY = "portal.tasks.daily"
KIND_ASSIGNED = "portal.tasks.assigned"
KIND_CONTRIBUTOR = "portal.tasks.contributor"
KIND_MENTION = "portal.tasks.mentioned"
SECTION_CONTRIBUTING = "Ich wirke mit"
SECTION_OVERDUE = "Überfällig"
SECTION_TODAY = "Heute fällig"
SECTION_STALE = "Liegengebliebene Tickets"
TICKET_WAIT_SECONDS = 45.0
"""So lange wartet ein Lauf der Tagesübersicht insgesamt auf Azure DevOps, für alle Empfänger
zusammen. Danach geht die Übersicht ohne die Tickets raus, die noch fehlen."""
TICKET_WORKERS = 4
"""So viele Personen fragt ein Lauf gleichzeitig ab."""
NOTE_TICKETS_FAILED = "Die Tickets aus Azure DevOps konnten nicht gelesen werden."
NOTE_TICKETS_CUT = (
    "Es sind mehr Tickets offen, als die Übersicht liest; berücksichtigt sind die mit der"
    " nächsten Fälligkeit."
)


class NotifyError(Exception):
    """Versand gescheitert; die Meldung ist ohne Secrets und darf ins Protokoll."""


@dataclass(frozen=True)
class Line:
    text: str
    link: str = ""


@dataclass(frozen=True)
class Section:
    title: str
    lines: tuple[Line, ...]
    more: int = 0


@dataclass(frozen=True)
class Message:
    """Eine Nachricht an eine Person; ``web/apps.py`` macht daraus E-Mail, Teams oder Webhook."""

    kind: str
    key: str
    """Tag (JJJJ-MM-TT), an Webhooks als ``day``."""
    owner: str
    """Benutzername der Person."""
    title: str
    intro: str
    sections: tuple[Section, ...]
    links: tuple[Line, ...] = ()

    @property
    def empty(self) -> bool:
        return not any(section.lines for section in self.sections)

    def text(self) -> str:
        """Kurzform als Text (Vorschau, Tests); die versendete Form baut die Anwendung
        Monitoring."""
        out = [self.title, "", self.intro, ""]
        for section in self.sections:
            out.append(section.title)
            out += [
                f"- {line.text}" + (f" <{line.link}>" if line.link else "")
                for line in section.lines
            ]
            if section.more:
                out.append(f"- … und {section.more} weitere")
            out.append("")
        out += [f"{line.text}: {line.link}" if line.link else line.text for line in self.links]
        return "\n".join(out).rstrip() + "\n"


Send = Callable[[int, Message], bool]
"""(Benutzer, Nachricht) → True gesendet, False kein Ziel; wirft bei einem Fehler."""


# --- Einstellungen je Benutzer -----------------------------------------------------------------


@dataclass(frozen=True)
class Prefs:
    daily: bool = True
    assign: bool = True
    tickets: bool = False
    """Eigene Tickets aus Azure DevOps in der Tagesübersicht (seit 4.9.0); Vorgabe aus."""


def _prefs(row: sqlite3.Row) -> Prefs:
    return Prefs(bool(row["daily"]), bool(row["assign"]), bool(row["tickets"]))


class PrefsStore:
    """Schalter je Benutzer unter Mein Konto → Benachrichtigungen; ohne Zeile sind
    Tagesübersicht und Sofortnachricht an, die Tickets in der Tagesübersicht aus."""

    def __init__(self, database: Database) -> None:
        self._db = database

    def get(self, user_id: int) -> Prefs:
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT daily, assign, tickets FROM task_notify_prefs WHERE user_id = ?",
                (user_id,),
            ).fetchone()
        return _prefs(row) if row else Prefs()

    def set(self, user_id: int, prefs: Prefs, *, now: datetime | None = None) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT INTO task_notify_prefs (user_id, daily, assign, tickets, updated_at)"
                " VALUES (?, ?, ?, ?, ?) ON CONFLICT (user_id) DO UPDATE SET"
                " daily = excluded.daily, assign = excluded.assign, tickets = excluded.tickets,"
                " updated_at = excluded.updated_at",
                (
                    user_id,
                    int(prefs.daily),
                    int(prefs.assign),
                    int(prefs.tickets),
                    to_db_timestamp(now or utc_now()),
                ),
            )

    def set_switches(
        self, user_id: int, *, daily: bool, assign: bool, tickets: bool | None = None
    ) -> None:
        """Für Mein Konto → Benachrichtigungen (kennt ``Prefs`` nicht). ``tickets`` None lässt
        den Schalter, wie er ist: Ohne Anbindung an Azure DevOps zeigt die Seite ihn nicht."""
        if tickets is None:
            tickets = self.get(user_id).tickets
        self.set(user_id, Prefs(daily=daily, assign=assign, tickets=tickets))

    def everything(self) -> dict[int, Prefs]:
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT user_id, daily, assign, tickets FROM task_notify_prefs"
            ).fetchall()
        return {row["user_id"]: _prefs(row) for row in rows}

    def silenced(self) -> set[int]:
        """Benutzer, die beides abgeschaltet haben: „erhält keine Benachrichtigung“."""
        return {
            uid for uid, prefs in self.everything().items() if not prefs.daily and not prefs.assign
        }


# --- Protokoll der Tagesübersicht --------------------------------------------------------------


@dataclass(frozen=True)
class DailyRun:
    day: str
    user_id: int
    attempts: int
    ok: bool
    summary: str
    sent_at: datetime


class DailyLog:
    def __init__(self, database: Database) -> None:
        self._db = database

    @staticmethod
    def _row(row: sqlite3.Row) -> DailyRun:
        return DailyRun(
            day=row["day"],
            user_id=row["user_id"],
            attempts=row["attempts"],
            ok=bool(row["ok"]),
            summary=row["summary"],
            sent_at=from_db_timestamp(row["sent_at"]),
        )

    def get(self, day: str, user_id: int) -> DailyRun | None:
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM task_digests WHERE day = ? AND user_id = ?", (day, user_id)
            ).fetchone()
        return self._row(row) if row else None

    def last_ok(self, user_id: int) -> datetime | None:
        """Zeitpunkt der letzten erfolgreichen Übersicht (auch einer ohne Inhalt)."""
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT MAX(sent_at) FROM task_digests WHERE user_id = ? AND ok = 1", (user_id,)
            ).fetchone()
        return from_db_timestamp(row[0]) if row and row[0] else None

    def record(self, day: str, user_id: int, *, ok: bool, summary: str, now: datetime) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT INTO task_digests (day, user_id, attempts, ok, summary, sent_at)"
                " VALUES (?, ?, 1, ?, ?, ?) ON CONFLICT (day, user_id) DO UPDATE"
                " SET attempts = attempts + 1, ok = excluded.ok, summary = excluded.summary,"
                " sent_at = excluded.sent_at",
                (day, user_id, int(ok), summary[:500], to_db_timestamp(now)),
            )

    def prune(self, now: datetime) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "DELETE FROM task_digests WHERE sent_at < ?",
                (to_db_timestamp(now - timedelta(days=KEEP_DAYS)),),
            )


# --- Versand -----------------------------------------------------------------------------------


def _visible(person: Person, task: Task) -> bool:
    """Eine eingeschränkte Person bekommt nur Aufgaben ihrer Sachgebiete gemeldet."""
    if not person.restricted:
        return True
    wanted = task.team.casefold()
    return any(wanted == team.casefold() for team in person.teams)


def _cap(title: str, lines: list[Line]) -> Section:
    return Section(title, tuple(lines[:MAX_LINES]), max(0, len(lines) - MAX_LINES))


def _days(count: int) -> str:
    return "1 Tag" if count == 1 else f"{count} Tage"


def _ticket_line(row: OwnRow) -> Line:
    """Ein Ticket als Zeile: am Wort „Ticket“ und der Nummer erkennbar, der Link führt nach
    Azure DevOps. Dahinter, was heute daran hängt, gerechnet wie auf „Meine Aufgaben“."""
    ticket = row.ticket
    text = f"Ticket {ticket.id}: {ticket.title}"
    if row.days_overdue and ticket.due is not None:
        text += f", fällig seit {ticket.due:%d.%m.%Y}"
    if ticket.priority:
        text += f", Priorität {ticket.priority}"
    if row.stale:
        text += f", liegengeblieben ({_days(row.days_inactive)} ohne Änderung)"
    return Line(text, ticket.url)


@dataclass
class TaskNotifier:
    database: Database
    repository: TaskRepository
    send: Send
    targets: Callable[[], set[int]]
    """Benutzer mit eingeschaltetem Standardziel."""
    zone: ZoneInfo
    daily_time: str = "07:00"
    base_url: str = ""
    own_tickets: Callable[[int], OwnTickets] | None = None
    """Liest die eigenen Tickets einer Person aus Azure DevOps; None ohne Anbindung."""
    ticket_wait: float = TICKET_WAIT_SECONDS
    prefs: PrefsStore = field(init=False)
    log: DailyLog = field(init=False)

    def __post_init__(self) -> None:
        self.prefs = PrefsStore(self.database)
        self.log = DailyLog(self.database)
        self._lock = keep(self.database.path, "tasks.daily", threading.Lock)

    # -- wann --------------------------------------------------------------------------------

    def _local(self, now: datetime) -> datetime:
        return now.astimezone(self.zone)

    def _slot_on(self, day: date) -> datetime:
        hour, _, minute = self.daily_time.partition(":")
        return datetime.combine(day, time(int(hour), int(minute)), tzinfo=self.zone)

    def slot(self, now: datetime) -> datetime | None:
        """Zeitpunkt der Übersicht am Tag von ``now``; None am Wochenende."""
        local = self._local(now)
        return None if local.weekday() >= 5 else self._slot_on(local.date())

    def previous_slot(self, now: datetime) -> datetime:
        """Zeitpunkt der Übersicht am Werktag davor (Montag: Freitag)."""
        day = self._local(now).date() - timedelta(days=1)
        while day.weekday() >= 5:
            day -= timedelta(days=1)
        return self._slot_on(day)

    def since(self, user_id: int, now: datetime) -> datetime:
        last = self.log.last_ok(user_id)
        if last is not None and last >= now - timedelta(days=LOOKBACK_DAYS):
            return last
        return self.previous_slot(now)

    # -- was ---------------------------------------------------------------------------------

    def _link(self, path: str) -> str:
        return f"{self.base_url.rstrip('/')}/{TASKS_APP}{path}" if self.base_url else ""

    def _links(self) -> tuple[Line, ...]:
        return (Line("Meine Aufgaben", self._link("/")),)

    @staticmethod
    def _extra(task: Task) -> str:
        """Kurz hinter der Zeile: Fortschritt (sobald es einen gibt) und hohe Priorität."""
        percent = f", {task.percent} %" if task.percent else ""
        return percent + (", Priorität hoch" if task.high else "")

    def _contributing(
        self, person: Person, today: date, since: datetime, names: dict[int, str]
    ) -> list[Line]:
        """Aufgaben, an denen die Person mitwirkt: überfällig, heute fällig oder seit der
        letzten Übersicht von jemand anderem eingetragen."""
        lines = []
        for entry in self.repository.contributions(person.id):
            task = entry.task
            if not _visible(person, task):
                continue
            parts = []
            if task.due_on is not None and task.due_on < today:
                parts.append(f"fällig seit {task.due_on:%d.%m.%Y}")
            elif task.due_on == today:
                parts.append("heute fällig")
            if entry.added_at > since and entry.added_by_id != person.id:
                who = names.get(entry.added_by_id, "") if entry.added_by_id is not None else ""
                parts.append("neu eingetragen" + (f" von {who}" if who else ""))
                if task.due_on is not None and task.due_on > today:
                    parts.append(f"fällig am {task.due_on:%d.%m.%Y}")
            if not parts:
                continue
            lead = names.get(task.assignee_id, "") if task.assignee_id is not None else ""
            text = f"{task.title} ({task.team}), verantwortlich: {lead or 'niemand'}, "
            lines.append(
                Line(text + ", ".join(parts) + self._extra(task), self._link(f"/{task.id}"))
            )
        return lines

    def daily_message(
        self, person: Person, now: datetime, since: datetime, own: OwnTickets | None = None
    ) -> Message:
        """``own``: die eigenen Tickets der Person, wenn sie sie in der Übersicht haben will;
        mit ``problem`` (nicht lesbar) steht dazu nur ein Satz in der Einleitung."""
        local = self._local(now)
        today = local.date()
        rows = own_rows(own, today) if own is not None and not own.problem else []
        names = {p.id: p.label for p in self.repository.people(TASKS_APP)}
        tasks = [t for t in self.repository.for_assignee(person.id) if _visible(person, t)]
        overdue = [
            Line(
                f"{t.title} ({t.team}), fällig seit {t.due_on:%d.%m.%Y}{self._extra(t)}",
                self._link(f"/{t.id}"),
            )
            for t in tasks
            if t.due_on is not None and t.due_on < today
        ]
        # Erst die Aufgaben, dann die Tickets, jedes in genau einem Abschnitt.
        overdue += [_ticket_line(row) for row in rows if row.due_key == "overdue"]
        due_today = [
            Line(f"{t.title} ({t.team}){self._extra(t)}", self._link(f"/{t.id}"))
            for t in tasks
            if t.due_on == today
        ]
        due_today += [_ticket_line(row) for row in rows if row.due_key == "today"]
        stale = [
            _ticket_line(row)
            for row in rows
            if row.stale and row.due_key not in ("overdue", "today")
        ]
        new = []
        for t in sorted(tasks, key=lambda t: t.assigned_at or since):
            if t.assigned_at is None or t.assigned_at <= since or t.assigned_by_id == person.id:
                continue
            who = names.get(t.assigned_by_id, "") if t.assigned_by_id is not None else ""
            text = f"{t.title} ({t.team})" + (f", von {who}" if who else "")
            if t.due_on is not None:
                text += f", fällig am {t.due_on:%d.%m.%Y}"
            new.append(Line(text + self._extra(t), self._link(f"/{t.id}")))
        comments = []
        for news in self.repository.comment_news(person.id, since):
            if not _visible(person, news.task):
                continue
            count = "1 neuer Kommentar" if news.count == 1 else f"{news.count} neue Kommentare"
            who = f" von {', '.join(news.authors)}" if news.authors else ""
            comments.append(
                Line(f"{news.task.title}: {count}{who}", self._link(f"/{news.task.id}#kommentare"))
            )
        sections = tuple(
            section
            for section in (
                _cap(SECTION_OVERDUE, overdue),
                _cap(SECTION_TODAY, due_today),
                _cap(SECTION_STALE, stale),
                _cap("Neu zugewiesen", new),
                _cap("Neue Kommentare", comments),
                _cap(SECTION_CONTRIBUTING, self._contributing(person, today, since, names)),
            )
            if section.lines
        )
        since_local = self._local(since)
        note = ""
        if own is not None and own.problem:
            note = f" {NOTE_TICKETS_FAILED}"
        elif own is not None and own.more:
            note = f" {NOTE_TICKETS_CUT}"
        return Message(
            kind=KIND_DAILY,
            key=today.isoformat(),
            owner=person.username,
            title=f"Tagesübersicht Aufgaben: {WEEKDAYS[today.weekday()]}, {today:%d.%m.%Y}",
            intro=f"Stand {local:%d.%m.%Y %H:%M}. Neu zugewiesen und neue Kommentare seit"
            f" {since_local:%d.%m.%Y %H:%M}.{note}",
            sections=sections,
            links=self._links(),
        )

    def assignment_message(self, task: Task, actor: str, now: datetime | None = None) -> Message:
        owner = next(
            (p.username for p in self.repository.people(TASKS_APP) if p.id == task.assignee_id),
            "",
        )
        due = f"Fällig am {task.due_on:%d.%m.%Y}" if task.due_on else "Ohne Fälligkeit"
        lines = [
            Line(f"{task.title} ({TERM.one} {task.team})", self._link(f"/{task.id}")),
            Line(due + self._extra(task)),
        ]
        return Message(
            kind=KIND_ASSIGNED,
            key=self._local(now or utc_now()).date().isoformat(),
            owner=owner,
            title=f"Aufgabe zugewiesen: {task.title}",
            intro=f"{actor} hat dir eine Aufgabe zugewiesen.",
            sections=(Section("Aufgabe", tuple(lines)),),
            links=self._links(),
        )

    def assignments_message(
        self, tasks: Sequence[Task], user_id: int, actor: str, now: datetime | None = None
    ) -> Message:
        """Eine Nachricht für alle Aufgaben, die eine Sammeländerung derselben Person zuweist;
        bei einer einzigen dieselbe wie bei der Zuweisung."""
        if len(tasks) == 1:
            return self.assignment_message(tasks[0], actor, now)
        people = {p.id: p.username for p in self.repository.people(TASKS_APP)}
        lines = [
            Line(
                f"{t.title} ({TERM.one} {t.team}), "
                + (f"fällig am {t.due_on:%d.%m.%Y}" if t.due_on else "ohne Fälligkeit")
                + self._extra(t),
                self._link(f"/{t.id}"),
            )
            for t in tasks
        ]
        return Message(
            kind=KIND_ASSIGNED,
            key=self._local(now or utc_now()).date().isoformat(),
            owner=people.get(user_id, ""),
            title=f"{len(tasks)} Aufgaben zugewiesen",
            intro=f"{actor} hat dir {len(tasks)} Aufgaben zugewiesen.",
            sections=(_cap("Aufgaben", lines),),
            links=self._links(),
        )

    def contributor_message(
        self, task: Task, user_id: int, actor: str, now: datetime | None = None
    ) -> Message:
        """Sofortnachricht an jemanden, den ein anderer als Mitwirkenden eingetragen hat."""
        people = {p.id: p for p in self.repository.people(TASKS_APP)}
        owner = people[user_id].username if user_id in people else ""
        lead = people[task.assignee_id].label if task.assignee_id in people else "niemand"
        due = f"Fällig am {task.due_on:%d.%m.%Y}" if task.due_on else "Ohne Fälligkeit"
        lines = [
            Line(f"{task.title} ({TERM.one} {task.team})", self._link(f"/{task.id}")),
            Line(f"Verantwortlich: {lead}"),
            Line(due + self._extra(task)),
        ]
        return Message(
            kind=KIND_CONTRIBUTOR,
            key=self._local(now or utc_now()).date().isoformat(),
            owner=owner,
            title=f"Mitwirkung an Aufgabe: {task.title}",
            intro=f"{actor} hat dich an einer Aufgabe als mitwirkend eingetragen.",
            sections=(Section("Aufgabe", tuple(lines)),),
            links=self._links(),
        )

    def mention_message(
        self, task: Task, user_id: int, actor: str, now: datetime | None = None
    ) -> Message:
        """Sofortnachricht an jemanden, den ein anderer in einem Kommentar erwähnt. Der Text des
        Kommentars bleibt im Portal, wie in der Tagesübersicht."""
        people = {p.id: p.username for p in self.repository.people(TASKS_APP)}
        due = f"Fällig am {task.due_on:%d.%m.%Y}" if task.due_on else "Ohne Fälligkeit"
        lines = [
            Line(f"{task.title} ({TERM.one} {task.team})", self._link(f"/{task.id}#kommentare")),
            Line(due + self._extra(task)),
        ]
        return Message(
            kind=KIND_MENTION,
            key=self._local(now or utc_now()).date().isoformat(),
            owner=people.get(user_id, ""),
            title=f"In einem Kommentar erwähnt: {task.title}",
            intro=f"{actor} hat dich in einem Kommentar zu einer Aufgabe erwähnt.",
            sections=(Section("Aufgabe", tuple(lines)),),
            links=self._links(),
        )

    # -- Versand -----------------------------------------------------------------------------

    def reaches(self, user_id: int) -> bool:
        """Bekommt die Person Sofortnachrichten: Standardziel und Schalter an?"""
        return self.prefs.get(user_id).assign and user_id in self.targets()

    def deliver_assignment(self, user_id: int, message: Message) -> None:
        """Sofortnachricht; läuft nach der Antwort und wirft nie (Protokoll nur mit Fehlerart)."""
        try:
            if not self.reaches(user_id):
                return
            self.send(user_id, message)
        except Exception as exc:  # Versand darf die Anfrage nie stören
            logger.warning(
                "Aufgaben: Sofortnachricht an Benutzer %s nicht zugestellt (%s)",
                user_id,
                type(exc).__name__,
            )

    def deliver_all(self, messages: Sequence[tuple[int, Message]]) -> None:
        """Mehrere Sofortnachrichten einer Anfrage (verantwortliche Person, Mitwirkende)."""
        for user_id, message in messages:
            self.deliver_assignment(user_id, message)

    def recipients(self) -> list[Person]:
        """Wer heute eine Übersicht bekommen kann: Zugriff, nicht gesperrt, Standardziel, an."""
        targets = self.targets()
        prefs = self.prefs.everything()
        return [
            person
            for person in self.repository.people(TASKS_APP)
            if person.has_access
            and not person.disabled
            and person.id in targets
            and prefs.get(person.id, Prefs()).daily
        ]

    def run_due(self, now: datetime | None = None) -> str | None:
        """Versendet, was jetzt fällig ist; None, wenn heute nichts (mehr) zu tun ist."""
        now = now or utc_now()
        slot = self.slot(now)
        if slot is None or self._local(now) < slot:
            return None
        day = self._local(now).date().isoformat()
        with self._lock:
            pending = []
            for person in self.recipients():
                previous = self.log.get(day, person.id)
                if previous is not None and (
                    previous.ok or now - previous.sent_at < timedelta(minutes=RETRY_MINUTES)
                ):
                    continue
                pending.append(person)
            if not pending:
                return None
            sent = empty = failed = 0
            tickets = self._read_tickets(pending)
            for person in pending:
                ok, summary = self._deliver(person, now, tickets.get(person.id))
                self.log.record(day, person.id, ok=ok, summary=summary, now=now)
                if not ok:
                    failed += 1
                    logger.warning("Tagesübersicht an %s: %s", person.username, summary)
                elif summary.startswith("gesendet"):
                    sent += 1
                else:
                    empty += 1
            self.log.prune(now)
            text = f"{sent} gesendet, {empty} ohne Inhalt, {failed} gescheitert"
            record_job(self.database, JOB_TASKS_DAILY, ok=not failed, summary=f"{day}: {text}")
            return text

    def _read_tickets(self, people: Sequence[Person]) -> dict[int, OwnTickets]:
        """Die eigenen Tickets aller, die sie in der Übersicht haben wollen, nebeneinander
        gelesen und zusammen höchstens ``ticket_wait`` Sekunden lang. Wer fehlt, steht mit
        ``OWN_FAILED`` drin; wer kein Zugriffstoken hat, gar nicht. Wirft nie: Die Tickets
        dürfen die Übersicht der Aufgaben weder verhindern noch aufhalten."""
        read = self.own_tickets
        if read is None or not people:
            return {}
        prefs = self.prefs.everything()
        wanted = [p.id for p in people if prefs.get(p.id, Prefs()).tickets]
        if not wanted:
            return {}
        # Kein ``with``: Das wartete am Ende auf jeden hängenden Abruf.
        pool = ThreadPoolExecutor(max_workers=TICKET_WORKERS, thread_name_prefix="tasks-daily")
        futures: dict[int, Future[OwnTickets]] = {uid: pool.submit(read, uid) for uid in wanted}
        try:
            wait(list(futures.values()), timeout=self.ticket_wait)
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
        found: dict[int, OwnTickets] = {}
        for user_id, future in futures.items():
            if future.cancelled() or not future.done():
                why = "Zeit abgelaufen"
            elif (error := future.exception()) is not None:
                # Nur die Art: Die Meldung könnte Adresse oder Antwort der Gegenstelle tragen.
                why = type(error).__name__
            else:
                own = future.result()
                if own.problem == OWN_MISSING:
                    continue
                found[user_id] = own
                if not own.problem:
                    continue
                why = f"Anbindung meldet „{own.problem}“"
            found.setdefault(user_id, OwnTickets(problem=OWN_FAILED))
            logger.warning(
                "Tagesübersicht: Tickets von Benutzer %d nicht gelesen (%s)", user_id, why
            )
        return found

    def _deliver(
        self, person: Person, now: datetime, own: OwnTickets | None = None
    ) -> tuple[bool, str]:
        message = self.daily_message(person, now, self.since(person.id, now), own)
        unread = "; Tickets nicht lesbar" if own is not None and own.problem else ""
        if message.empty:
            return True, f"ohne Inhalt, nichts gesendet{unread}"
        try:
            delivered = self.send(person.id, message)
        except NotifyError as exc:
            return False, str(exc)
        except Exception as exc:  # unerwartet: nur die Art, nie Adresse oder Antwort
            return False, f"Versand gescheitert ({type(exc).__name__})"
        if not delivered:
            return True, "ohne Ziel, nichts gesendet"
        lines = sum(len(s.lines) + s.more for s in message.sections)
        return True, f"gesendet, {len(message.sections)} Abschnitte, {lines} Einträge{unread}"


async def run_daily_scheduler(notifier: TaskNotifier) -> None:
    """Prüft jede Minute, ob die Tagesübersicht fällig ist."""
    await run_periodic(JOB_TASKS_DAILY, notifier.run_due, interval=CHECK_SECONDS, log=logger)
