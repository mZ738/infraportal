"""Aufgaben: was die Module der Oberfläche von create_app bekommen."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime

from fastapi import Request
from starlette.background import BackgroundTask

from ...config import TICKETS_APP, Settings
from ...db import Database
from ...repository import Session
from ...tasklinks import OwnTicketSource, TaskTicket, TicketFactsReader
from ...ui.kit import Note, Render, can_write
from ..models import Person, Task, TicketDigits
from ..options import OptionStore
from ..presets import PresetRepository
from ..repository import TaskRepository


@dataclass(frozen=True)
class TasksContext:
    """Dienste und Helfer aus create_app; jedes Modul nimmt sich, was es braucht."""

    settings: Settings
    repository: TaskRepository
    presets: PresetRepository
    """Seit 3.63.0: Vorlagen für Aufgaben und Checklisten."""
    render: Render
    note: Note
    load: Callable[[int], Task]
    """Die Aufgabe, sonst 404 (auch wenn das Sachgebiet sie verbirgt)."""
    now: Callable[[], datetime]
    today: Callable[[], date]
    people: Callable[[], list[Person]]
    visible_teams: Callable[[], list[str]]
    """Sachgebiete zur Auswahl: aus den Aufgaben und der Vorschlagsliste, nur erlaubte."""
    announce: Callable[[int, int | None, Session, Sequence[int]], BackgroundTask | None]
    """(Aufgabe, verantwortliche Person vorher, Sitzung, neu eingetragene Mitwirkende) →
    Sofortnachricht an die neue verantwortliche Person und an neue Mitwirkende, falls jemand
    anderes sie gesetzt hat; als Hintergrundaufgabe der Antwort."""
    announce_many: Callable[[Sequence[int], int, Session], BackgroundTask | None]
    """(Aufgaben, neue verantwortliche Person, Sitzung) → eine gebündelte Sofortnachricht nach
    einer Sammeländerung; keine an einen selbst."""
    announce_mentions: Callable[[Task, Session, Sequence[int]], tuple[BackgroundTask | None, bool]]
    """(Aufgabe, Sitzung, Erwähnte) → Sofortnachrichten als Hintergrundaufgabe der Antwort, je
    Person eine und nie an einen selbst; dazu, ob jemand davon keine bekommt."""
    database: Database
    allowed: Callable[[Session | None], Callable[[str], bool]]
    """Für ``#``-Verweise (Stufe 3): darf dieser Benutzer die Anwendung öffnen (eingeschaltet
    und Rolle)?"""
    options: OptionStore
    """Eigene Einstellungen je Benutzer: was „Meine Aufgaben“ zeigt."""
    tickets_of: Callable[[int], list[TaskTicket]] | None = None
    """Tickets, die aus einer Aufgabe heraus angelegt wurden (Anwendung Tickets, Stufe 3)."""
    ticket_url: Callable[[int], str] | None = None
    """Adresse eines Tickets, von dem nur die Nummer bekannt ist; leer ohne Anbindung."""
    ticket_facts: TicketFactsReader | None = None
    """Seit 3.55.0: Typ, Status, Mandant und Zuweisung der Tickets, live aus Azure DevOps;
    None ohne lesende Anbindung."""
    own_tickets: OwnTicketSource | None = None
    """Offene Tickets, die der Person in Azure DevOps zugewiesen sind, gelesen mit ihrem eigenen
    Zugriffstoken; None ohne Anbindung an Azure DevOps (dann zeigt die Seite nur Aufgaben)."""

    @property
    def ticket_digits(self) -> TicketDigits:
        """Wie viele Stellen eine von Hand vermerkte Ticketnummer hat."""
        return TicketDigits(*self.settings.tasks_ticket_digits)

    def ticket_form(self, session: Session, task: Task) -> str:
        """Adresse für „Ticket anlegen“: nur, wer in der Anwendung Tickets anlegen darf."""
        user = session.user
        if not self.settings.is_enabled(TICKETS_APP) or not user.can_use(TICKETS_APP):
            return ""
        return f"/{TICKETS_APP}/?task={task.id}" if user.within(TICKETS_APP).can_write else ""

    def may_create(self, request: Request, session: Session) -> bool:
        """Aufgaben anlegen: Rolle „Benutzer“ oder Leitung mindestens eines Sachgebiets
        (seit 3.51.0; dann nur in den geleiteten Sachgebieten, ``may_team``)."""
        return can_write(request) or bool(session.user.lead_teams)

    def may_team(self, request: Request, session: Session, team: str) -> bool:
        """Aufgaben dieses Sachgebiets anlegen, zuweisen und bearbeiten."""
        return can_write(request) or session.user.leads(team)

    def may_edit(self, request: Request, session: Session, task: Task) -> bool:
        """Bearbeiten, zuweisen, Mitwirkende und Checkliste pflegen: Rolle „Benutzer“ oder
        die Leitung des Sachgebiets der Aufgabe."""
        return self.may_team(request, session, task.team)

    def may_status(self, request: Request, session: Session, task: Task) -> bool:
        """Status ändern: Rolle „Benutzer“, Leitung oder die verantwortliche Person."""
        return self.may_edit(request, session, task) or task.assignee_id == session.user.id

    def may_work(self, request: Request, session: Session, task: Task) -> bool:
        """Checkliste abhaken, kommentieren, Fortschritt setzen: Rolle „Benutzer“, die
        verantwortliche Person oder Mitwirkende."""
        return self.may_edit(request, session, task) or task.involves(session.user.id)

    def candidates(self, team: str) -> list[Person]:
        """Wer einer Aufgabe in diesem Sachgebiet zugewiesen werden kann."""
        return [person for person in self.people() if person.selectable_in(team)]

    def labels(self) -> dict[int, str]:
        return {person.id: person.label for person in self.people()}
