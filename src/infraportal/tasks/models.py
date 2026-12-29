"""Aufgaben: Konstanten, Fehler und Datenklassen (aus ``repository.py``).

Hier steht nichts, was die Datenbank anspricht; gelesen und geschrieben wird über
``TaskRepository`` (``repository.py``).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

from .recurrence import RECUR_NONE, recurrence_title

STATUS_OPEN = "offen"
STATUS_WORKING = "in_arbeit"
STATUS_WAITING = "wartet"
STATUS_DONE = "erledigt"
STATUS_TITLES = {
    STATUS_OPEN: "Offen",
    STATUS_WORKING: "In Arbeit",
    STATUS_WAITING: "Wartet",
    STATUS_DONE: "Erledigt",
}
PRIORITY_NORMAL = "normal"
PRIORITY_HIGH = "hoch"
PRIORITY_TITLES = {PRIORITY_NORMAL: "normal", PRIORITY_HIGH: "hoch"}

ARCHIVE_DAYS = 14
"""Erledigte Aufgaben wandern nach so vielen Tagen ins Archiv."""
MAX_TITLE = 200
MAX_DESCRIPTION = 4000
MAX_WAITING = 200
MAX_ITEM = 200
MAX_ITEMS = 50
MAX_COMMENT = 4000
MAX_COMMENTS = 500
MAX_CONTRIBUTORS = 20
MAX_BLOCKED_REASON = 300
MAX_BLOCKERS = 10
BLOCKABLE = frozenset({STATUS_OPEN, STATUS_WORKING, STATUS_WAITING})
"""Seit 3.65.0: Blockiert ist kein Status, sondern kommt zu jedem nicht erledigten hinzu, auch zu
„Wartet“ (Wartet = der Ball liegt woanders, Blockiert = man würde
weiterarbeiten, kann aber nicht). Nur „Erledigt“ hebt die Blockade auf."""
PROGRESS_STEP = 10
PROGRESS_CHOICES = tuple(range(0, 101, PROGRESS_STEP))

FIELD_STATUS = "status"
FIELD_ASSIGNEE = "assignee"
FIELD_DUE = "due_on"
FIELD_START = "start_on"
FIELD_CREATED = "created"
FIELD_TICKET = "ticket"
FIELD_RECURRENCE = "recurrence"
FIELD_SUCCESSOR = "successor"
FIELD_PROGRESS = "progress"
FIELD_CONTRIBUTOR_ADDED = "contributor_added"
FIELD_CONTRIBUTOR_REMOVED = "contributor_removed"
FIELD_TICKET_NOTED = "ticket_noted"
FIELD_TICKET_REMOVED = "ticket_removed"
FIELD_AFTER_TICKETS = "after_tickets"
FIELD_BLOCKED = "blocked"
FIELD_AUTO = "auto"
EVENT_TITLES = {
    FIELD_STATUS: "Status",
    FIELD_ASSIGNEE: "Verantwortlich",
    FIELD_DUE: "Fälligkeit",
    FIELD_START: "Beginn",
    FIELD_CREATED: "Angelegt",
    FIELD_TICKET: "Ticket angelegt",
    FIELD_RECURRENCE: "Wiederholung",
    FIELD_SUCCESSOR: "Folgeaufgabe angelegt",
    FIELD_PROGRESS: "Fortschritt",
    FIELD_CONTRIBUTOR_ADDED: "Mitwirkende hinzugefügt",
    FIELD_CONTRIBUTOR_REMOVED: "Mitwirkende entfernt",
    FIELD_TICKET_NOTED: "Ticket vermerkt",
    FIELD_TICKET_REMOVED: "Ticket entfernt",
    FIELD_AFTER_TICKETS: "Nach den Tickets",
    FIELD_BLOCKED: "Blockiert",
    FIELD_AUTO: "Automatisch",
}
AFTER_NOTHING = ""
AFTER_DONE = "erledigt"
AFTER_REVIEW = "pruefung"
AFTER_TITLES = {
    AFTER_NOTHING: "Nichts weiter",
    AFTER_DONE: "Aufgabe erledigen",
    AFTER_REVIEW: "Aufgabe zur Prüfung (90 %)",
}
"""Seit 3.59.0: was geschieht, wenn ein Ticket den letzten offenen Punkt der Checkliste
abhakt (``tasks.after_tickets``)."""
REVIEW_PERCENT = 90
"""Fortschritt einer Aufgabe „zur Prüfung“: alle Punkte abgehakt, aber noch nicht erledigt."""
MAX_TICKETS = 50
"""So viele Tickets lassen sich an einer Aufgabe von Hand vermerken."""
NOBODY = "niemand"
"""Im Verlauf: Die Aufgabe hatte keine verantwortliche Person (Altbestand, Benutzer gelöscht)."""
PORTAL_AUTHOR = "Portal"
"""Verfasser der Kommentare, die das Portal selbst schreibt („Ticket … angelegt von …“)."""


class LimitError(ValueError):
    """Zu viele Punkte, Kommentare oder Mitwirkende an einer Aufgabe."""


@dataclass(frozen=True)
class TicketDigits:
    """Stellen einer Ticketnummer, die von Hand vermerkt wird (``TASKS_TICKET_MIN_DIGITS``,
    ``TASKS_TICKET_MAX_DIGITS``; seit 5.0.0, bis dahin fest sechs)."""

    minimum: int
    maximum: int

    def number(self, raw: str) -> int | None:
        """Nummer aus dem Formular, ``#`` davor ist erlaubt; None, wenn die Eingabe keine
        solche Nummer ist (auch mit führender Null)."""
        value = raw.strip().removeprefix("#")
        if not self.minimum <= len(value) <= self.maximum:
            return None
        if not value.isascii() or not value.isdigit() or value[0] == "0":
            return None
        return int(value)

    @property
    def text(self) -> str:
        """Für Hinweis und Fehlermeldung, z. B. „genau 6 Ziffern“ oder „1 bis 9 Ziffern“."""
        if self.minimum == self.maximum:
            return "genau 1 Ziffer" if self.minimum == 1 else f"genau {self.minimum} Ziffern"
        return f"{self.minimum} bis {self.maximum} Ziffern"

    @property
    def pattern(self) -> str:
        """Dieselbe Prüfung für das Attribut ``pattern`` des Eingabefelds."""
        low, high = self.minimum - 1, self.maximum - 1
        return f"#?[1-9][0-9]{{{low if low == high else f'{low},{high}'}}}"


def percent_of(
    status: str, stored: int, items_total: int, items_done: int, *, review: bool = False
) -> int:
    """Fortschritt zur Anzeige: erledigt 100, mit Checkliste daraus gerechnet (kaufmännisch
    gerundet, 2 von 4 = 50), sonst der von Hand gesetzte Wert. ``review``: Die Aufgabe geht
    nach den Tickets zur Prüfung, dann bleibt eine vollständige Checkliste bei 90."""
    if status == STATUS_DONE:
        return 100
    if review and items_total > 0 and items_done >= items_total:
        return REVIEW_PERCENT
    if items_total > 0:
        return (200 * items_done + items_total) // (2 * items_total)
    return stored


def percent_text(value: int) -> str:
    return f"{value} %"


@dataclass(frozen=True)
class Person:
    """Ein Benutzer des Portals, wie ihn die Zuweisung braucht."""

    id: int
    username: str
    display_name: str
    has_access: bool
    """Admin oder eine Rolle in der Anwendung Aufgaben."""
    logged_in: bool
    """Hat sich schon einmal angemeldet."""
    disabled: bool
    teams: tuple[str, ...]
    """Sachgebiete, denen die Person angehört (Verwaltung → Benutzer), auch bei Admins. Seit
    3.48.0 unabhängig davon, ob sie darauf eingeschränkt ist; bis 3.47.1 galt, wer nicht
    eingeschränkt war, als Mitglied jedes Sachgebiets."""
    restricted: bool = False
    """Sieht nur Einträge ihrer Sachgebiete (nie bei Admins)."""

    @property
    def label(self) -> str:
        return self.display_name or self.username

    def selectable_in(self, team: str) -> bool:
        """Wählbar im Sachgebiet: angemeldet gewesen, nicht gesperrt, Zugriff, Sachgebiet passt."""
        if not (self.logged_in and not self.disabled and self.has_access):
            return False
        wanted = team.strip().casefold()
        return any(wanted == own.casefold() for own in self.teams)


class BlockError(ValueError):
    """Blockade nicht gespeichert; ``code`` ist der Schlüssel der Meldung (web/common.py)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Task:
    id: int
    title: str
    description: str
    team: str
    assignee_id: int | None
    assignee_name: str
    status: str
    waiting_for: str
    due_on: date | None
    priority: str
    tenants: str
    created_by: str
    created_at: datetime
    updated_at: datetime
    done_at: datetime | None
    items_total: int = 0
    items_done: int = 0
    comments: int = 0
    assigned_at: datetime | None = None
    """Seit 3.47.0 (Stufe 2): wann die Person zuletzt gesetzt wurde; leer bei älteren."""
    assigned_by_id: int | None = None
    """Wer sie gesetzt hat; leer bei älteren oder gelöschtem Benutzer."""
    recurrence: str = RECUR_NONE
    """Takt der Wiederholung (``recurrence.py``); leer = keine."""
    recurrence_day: int | None = None
    """Gewünschter Tag im Monat bei einem Takt in Monaten (31 bleibt 31)."""
    follows_id: int | None = None
    """Die Aufgabe, auf die diese folgt; leer, wenn es keine gibt oder sie gelöscht ist."""
    recurred_at: datetime | None = None
    """Wann aus dieser Aufgabe die Folgeaufgabe entstand; dann entsteht keine zweite."""
    progress: int = 0
    """Von Hand gesetzter Fortschritt (0 bis 100 in Zehnerschritten); zur Anzeige ``percent``."""
    contributor_ids: tuple[int, ...] = ()
    """Mitwirkende (Benutzer), aufsteigend nach Nummer; Namen kennt die Oberfläche."""
    start_on: date | None = None
    """Seit 3.51.0: von Hand gesetzter Beginn (freiwillig), für den Zeitstrahl."""
    started_at: datetime | None = None
    """Wann die Aufgabe zum ersten Mal nicht mehr „Offen“ war; bleibt danach stehen."""
    after_tickets: str = AFTER_NOTHING
    """Seit 3.59.0: leer, ``erledigt`` oder ``pruefung`` (``AFTER_TITLES``)."""
    ticket_items: int = 0
    """So viele Punkte der Checkliste sind an ein Ticket gebunden."""
    blocked_reason: str = ""
    """Seit 3.65.0: Grund der Blockade; leer = nicht blockiert."""
    blocker_ids: tuple[int, ...] = ()
    """Aufgaben, von denen die Blockade abhängt, aufsteigend."""
    blocked_ticket: int | None = None
    """Seit 3.70.0: Ticket in Azure DevOps, auf das die Blockade wartet; ist es erledigt oder
    geschlossen, hebt das Portal sie auf (sobald auch keine abhängige Aufgabe mehr offen ist)."""
    auto_kind: str = ""
    """Vom Portal aus einem Ablauf angelegt (``tasks/expiry.py``): ``certificate``,
    ``license`` oder ``credential``; leer = von einem Menschen angelegt."""

    @property
    def automatic(self) -> bool:
        return bool(self.auto_kind)

    @property
    def blocked(self) -> bool:
        return bool(self.blocked_reason)

    @property
    def after_title(self) -> str:
        return AFTER_TITLES.get(self.after_tickets, self.after_tickets)

    @property
    def in_review(self) -> bool:
        """Alle Punkte abgehakt, die Aufgabe wartet auf die Prüfung (90 %)."""
        return (
            self.after_tickets == AFTER_REVIEW
            and not self.is_done
            and self.items_total > 0
            and self.items_done >= self.items_total
        )

    @property
    def begin(self) -> date | None:
        """Beginn für den Zeitstrahl: das Feld „Beginn“, sonst der Tag, an dem die Aufgabe
        zum ersten Mal nicht mehr offen war (Tag in UTC)."""
        if self.start_on is not None:
            return self.start_on
        return self.started_at.date() if self.started_at is not None else None

    @property
    def progress_computed(self) -> bool:
        """Der Fortschritt kommt aus der Checkliste und ist von Hand nicht änderbar."""
        return self.items_total > 0

    @property
    def percent(self) -> int:
        return percent_of(
            self.status,
            self.progress,
            self.items_total,
            self.items_done,
            review=self.after_tickets == AFTER_REVIEW,
        )

    def involves(self, user_id: int) -> bool:
        """Verantwortlich oder mitwirkend."""
        return self.assignee_id == user_id or user_id in self.contributor_ids

    @property
    def recurrence_title(self) -> str:
        return recurrence_title(self.recurrence)

    @property
    def recurs(self) -> bool:
        """Erledigen legt eine Folgeaufgabe an: Wiederholung gesetzt und noch keine entstanden."""
        return bool(self.recurrence) and self.recurred_at is None and self.due_on is not None

    @property
    def status_title(self) -> str:
        return STATUS_TITLES.get(self.status, self.status)

    @property
    def is_done(self) -> bool:
        return self.status == STATUS_DONE

    @property
    def high(self) -> bool:
        return self.priority == PRIORITY_HIGH

    def overdue(self, today: date) -> bool:
        return not self.is_done and self.due_on is not None and self.due_on < today


@dataclass(frozen=True)
class TaskInput:
    title: str
    team: str
    description: str = ""
    assignee_id: int | None = None
    status: str = STATUS_OPEN
    waiting_for: str = ""
    due_on: date | None = None
    priority: str = PRIORITY_NORMAL
    tenants: str = ""
    recurrence: str = RECUR_NONE
    start_on: date | None = None
    contributor_ids: tuple[int, ...] | None = None
    """Mitwirkende; None lässt sie beim Speichern, wie sie sind."""

    @classmethod
    def of(cls, task: Task) -> TaskInput:
        """Der heutige Stand einer Aufgabe, um einzelne Felder zu ersetzen (Sammeländerung)."""
        return cls(
            title=task.title,
            team=task.team,
            description=task.description,
            assignee_id=task.assignee_id,
            status=task.status,
            waiting_for=task.waiting_for,
            due_on=task.due_on,
            priority=task.priority,
            tenants=task.tenants,
            recurrence=task.recurrence,
            start_on=task.start_on,
        )


@dataclass(frozen=True)
class Contribution:
    """Eine Aufgabe, an der jemand mitwirkt, mit dem Zeitpunkt und wer ihn eingetragen hat."""

    task: Task
    added_at: datetime
    added_by_id: int | None


@dataclass(frozen=True)
class ChecklistItem:
    id: int
    position: int
    text: str
    done: bool
    ticket: int | None = None
    """Seit 3.59.0: Nummer des Tickets, an das der Punkt gebunden ist; das Portal hakt ihn
    ab, von Hand geht das nicht."""


@dataclass(frozen=True)
class TicketItem:
    """Ein an ein Ticket gebundener Punkt einer nicht erledigten Aufgabe (für den Abgleich)."""

    task_id: int
    item_id: int
    number: int
    done: bool


@dataclass(frozen=True)
class Mention:
    """Eine Erwähnung im Text eines Kommentars: Stelle, Länge (mit „@“) und Person."""

    start: int
    length: int
    user_id: int


@dataclass(frozen=True)
class Comment:
    id: int
    author_id: int | None
    author_name: str
    text: str
    created_at: datetime
    mentions: tuple[Mention, ...] = ()


@dataclass(frozen=True)
class NotedTicket:
    """Ein Ticket, das von Hand an der Aufgabe vermerkt wurde: nur die Nummer (3.51.0)."""

    number: int
    added_at: datetime
    added_by: str


@dataclass(frozen=True)
class CommentNews:
    """Neue Kommentare anderer an einer Aufgabe (Tagesübersicht)."""

    task: Task
    count: int
    authors: tuple[str, ...]


@dataclass(frozen=True)
class Event:
    at: datetime
    actor: str
    field: str
    old_value: str
    new_value: str

    @property
    def title(self) -> str:
        return EVENT_TITLES.get(self.field, self.field)
