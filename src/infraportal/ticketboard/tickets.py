"""Liegengebliebene Tickets: die Abfrage an Azure DevOps und was das Portal daraus liest.

Die Übersicht verschickt keine Erinnerungen. Die Fristen je Priorität und die Ausschlüsse nach
Zustand, Typ und Tag sind Einstellungen (config.py).

Zur zugewiesenen Person merkt sich das Portal nur, ob es eine gibt. Name, Konto und Mailadresse
liest es erst auf Knopfdruck (people.py) und speichert sie nicht.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, tzinfo

from .config import BoardSettings

FIELD_ID = "System.Id"
FIELD_TITLE = "System.Title"
FIELD_PROJECT = "System.TeamProject"
FIELD_TYPE = "System.WorkItemType"
FIELD_STATE = "System.State"
FIELD_CREATED = "System.CreatedDate"
FIELD_CHANGED = "System.ChangedDate"
FIELD_ASSIGNED = "System.AssignedTo"
FIELD_TAGS = "System.Tags"
BASE_FIELDS = (
    FIELD_ID,
    FIELD_TITLE,
    FIELD_PROJECT,
    FIELD_TYPE,
    FIELD_STATE,
    FIELD_CREATED,
    FIELD_CHANGED,
    FIELD_ASSIGNED,
    FIELD_TAGS,
)


def wiql_string(value: str) -> str:
    """Text als WIQL-Literal; ein Hochkomma wird verdoppelt."""
    return "'" + value.replace("'", "''") + "'"


def build_wiql(projects: list[str], settings: BoardSettings, due_field: str) -> str:
    """Offene Tickets, die seit der kürzesten Frist unverändert sind oder deren Termin vorbei
    ist. ``projects`` leer heißt: alle Projekte. Feldnamen sind beim Laden als Referenznamen
    geprüft (keine Leerzeichen, kein Schrägstrich); eckige Klammern schließt die Prüfung hier
    zusätzlich aus."""
    if due_field and ("[" in due_field or "]" in due_field):
        raise ValueError("Feldname mit eckiger Klammer")
    age = f"[{FIELD_CHANGED}] <= @Today - {settings.min_days}"
    if due_field:
        age = f"({age} OR [{due_field}] < @Today)"
    clauses = [age]
    if projects:
        names = " OR ".join(f"[{FIELD_PROJECT}] = {wiql_string(name)}" for name in projects)
        clauses.append(f"({names})")
    if settings.excluded_states:
        states = ", ".join(wiql_string(name) for name in settings.excluded_states)
        clauses.append(f"[{FIELD_STATE}] NOT IN ({states})")
    if settings.excluded_types:
        types = ", ".join(wiql_string(name) for name in settings.excluded_types)
        clauses.append(f"[{FIELD_TYPE}] NOT IN ({types})")
    where = "\n    AND ".join(clauses)
    return f"SELECT [{FIELD_ID}]\nFROM WorkItems\nWHERE {where}\nORDER BY [{FIELD_CHANGED}]"


@dataclass(frozen=True)
class Ticket:
    id: int
    title: str
    project: str
    type: str
    state: str
    priority: str
    created: datetime | None
    changed: datetime
    due: date | None
    assigned: bool


def _moment(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        found = datetime.fromisoformat(value)
    except ValueError:
        return None
    return found if found.tzinfo is not None else None


def _priority(value: object) -> str:
    """Text oder Zahl: Das mitgelieferte Feld „Priority“ ist eine Ganzzahl."""
    if isinstance(value, bool) or value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return " ".join(str(value).split())[:64]


def parse_ticket(
    item: dict[str, object], settings: BoardSettings, due_field: str, zone: tzinfo
) -> Ticket | None:
    """Ein Eintrag aus „Get Work Items Batch“; None, wenn er nicht in die Übersicht gehört
    (Tag ausgenommen) oder unlesbar ist."""
    fields = item.get("fields")
    number = item.get("id")
    if not isinstance(fields, dict) or isinstance(number, bool) or not isinstance(number, int):
        return None
    changed = _moment(fields.get(FIELD_CHANGED))
    if changed is None:
        return None
    tags = str(fields.get(FIELD_TAGS) or "")
    if settings.excluded_tag and settings.excluded_tag.casefold() in tags.casefold():
        return None
    due_at = _moment(fields.get(due_field)) if due_field else None
    return Ticket(
        id=number,
        title=" ".join(str(fields.get(FIELD_TITLE) or "").split())[:255],
        project=str(fields.get(FIELD_PROJECT) or ""),
        type=str(fields.get(FIELD_TYPE) or ""),
        state=str(fields.get(FIELD_STATE) or ""),
        priority=_priority(fields.get(settings.priority_field)),
        created=_moment(fields.get(FIELD_CREATED)),
        changed=changed,
        due=due_at.astimezone(zone).date() if due_at is not None else None,
        assigned=bool(fields.get(FIELD_ASSIGNED)),
    )


@dataclass(frozen=True)
class Rated:
    """Ein Ticket mit dem, was die Übersicht daran bewertet (Stand: ``today``)."""

    ticket: Ticket
    days_inactive: int
    threshold: int
    due_known: bool
    """Ist ein Terminfeld eingerichtet? Ohne gibt es weder „überschritten“ noch „fehlt“."""
    today: date

    @property
    def stale(self) -> bool:
        return self.days_inactive >= self.threshold

    @property
    def due_passed(self) -> bool:
        return self.ticket.due is not None and self.ticket.due < self.today

    @property
    def due_missing(self) -> bool:
        return self.due_known and self.ticket.due is None

    @property
    def days_overdue(self) -> int:
        return (self.today - self.ticket.due).days if self.ticket.due and self.due_passed else 0

    @property
    def relevant(self) -> bool:
        """Die Abfrage holt ab der kürzesten Frist; gezeigt wird, was seine eigene Frist
        erreicht hat oder dessen Termin vorbei ist."""
        return self.stale or self.due_passed


def rate(
    ticket: Ticket, settings: BoardSettings, due_known: bool, today: date, zone: tzinfo
) -> Rated:
    changed = ticket.changed.astimezone(zone).date()
    return Rated(
        ticket=ticket,
        days_inactive=max((today - changed).days, 0),
        threshold=settings.threshold(ticket.priority),
        due_known=due_known,
        today=today,
    )
