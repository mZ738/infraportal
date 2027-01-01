"""Tickets: was die Module der Oberfläche von create_app bekommen."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from typing import Protocol

from fastapi import Request
from fastapi.responses import Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from ...audit import AuditLog
from ...config import TASKS_APP
from ...db import Database
from ...integrations.azuredevops.client import AzureDevOpsError
from ...integrations.azuredevops.config import AzureDevOpsConfig
from ...repository import Session
from ...tasklinks import TicketFactsReader
from ...ui.kit import can_write, current_session, sees
from ..config import TicketAppSettings
from ..epics import EpicChoice, EpicRepository, choose
from ..form import People
from ..formtemplates import TemplateRepository
from ..repository import TicketRepository
from ..tree import MAX_DEPTH, TicketClient, Tree, TreeCache
from .common import TaskTicketed, TaskTitle, Teams, Tenants, _int


class TicketRender(Protocol):
    """Seite der Anwendung rendern; anders als ``ui.kit.Render`` immer mit Sitzung."""

    def __call__(
        self,
        request: Request,
        name: str,
        session: Session,
        *,
        status_code: int = 200,
        **context: object,
    ) -> Response: ...


def chosen_from(values: Callable[[str], str | None]) -> list[int | None]:
    """Die gewählten Elemente je Ebene (``l0`` … ``lN``) aus Adresse oder Formular."""
    return [_int(values(f"l{depth}")) for depth in range(MAX_DEPTH + 1)]


@dataclass(frozen=True)
class TicketsContext:
    """Dienste und Helfer aus create_app; jedes Modul nimmt sich, was es braucht."""

    config: TicketAppSettings
    devops: AzureDevOpsConfig | None
    client: TicketClient | None
    database: Database
    repository: TicketRepository
    epics: EpicRepository
    templates: TemplateRepository
    """Formularvorlagen für „Ticket anlegen“."""
    cache: TreeCache | None
    render: TicketRender
    work_item_url: Callable[[str, int], str]
    today: Callable[[], date]
    """Heute in der Zeitzone des Portals."""
    audit: AuditLog | None = None
    tenants: Tenants | None = None
    teams: Teams | None = None
    people: People | None = None
    task_title: TaskTitle | None = None
    task_ticketed: TaskTicketed | None = None
    ticket_client: Callable[[int], TicketClient | None] | None = None
    """Seit 4.2.0: Zugang einer Person (Benutzer-ID) zum Lesen, ohne eigenes Token der
    gemeinsame."""
    ticket_writer: Callable[[int], TicketClient | None] | None = None
    """Zugang einer Person zum Anlegen: nur ihr eigenes Token, sonst ``OwnTokenRequired``."""
    ticket_facts: TicketFactsReader | None = None
    due_known: dict[str, tuple[float, bool]] = field(default_factory=dict)
    """Gemerkt je Projekt: (gültig bis, Fälligkeit verlangt); „Neu lesen“ leert es."""

    def client_of(self, session: Session) -> TicketClient | None:
        """Der Zugang, mit dem diese Person liest (Vorschau der Spezialfunktionen): ihr eigener,
        ohne eigenes Token der gemeinsame. Die Hierarchie liest immer der gemeinsame: Sie ist
        für alle dieselbe und wird zwischengespeichert."""
        if self.client is None or self.ticket_client is None:
            return self.client
        return self.ticket_client(session.user.id) or self.client

    def writer_of(self, session: Session) -> TicketClient | None:
        """Der Zugang, mit dem diese Person anlegt: nur der mit ihrem eigenen Token. Ohne eines
        ``OwnTokenRequired``; auf das gemeinsame Token fällt nichts zurück."""
        if self.client is None or self.ticket_writer is None:
            return self.client
        return self.ticket_writer(session.user.id)

    @property
    def due_field(self) -> str:
        return self.devops.due_date_field if self.devops is not None else ""

    def tree_or_error(self, *, fresh: bool = False) -> tuple[Tree | None, str]:
        if self.cache is None or not self.config.epics:
            return None, ""
        try:
            return self.cache.get(fresh=fresh), ""
        except AzureDevOpsError as exc:
            return None, str(exc)

    def epic_choice(
        self, session: Session, tree: Tree, chosen: list[int | None], *, want_all: bool = False
    ) -> EpicChoice:
        """Die Hierarchie mit den Epics, die dieser Benutzer wählen kann (seit 4.4.0)."""
        teams = self.epics.teams()
        if not teams:
            return EpicChoice(tree)
        limits = session.user.teams
        return choose(
            tree,
            teams,
            limits if limits is not None else self.epics.member_teams(session.user.id),
            restricted=limits is not None,
            want_all=want_all,
            selected=chosen[0] if chosen else None,
        )

    def origin_of(self, request: Request, raw: str | None) -> tuple[int, str] | None:
        """Die Aufgabe, aus der heraus das Ticket entsteht: (Nummer, Titel) oder None.

        Mit ihr kommt nur die Nummer; geprüft wird hier, dass es die Aufgabe gibt und der
        Benutzer sie sehen und in dieser Anwendung anlegen darf, sonst 404. Ohne die Anwendung
        Aufgaben gibt es keine Herkunft, und ``task`` in der Adresse bleibt ohne Wirkung."""
        if self.task_title is None or not raw:
            return None
        task_id = _int(raw)
        title = (
            self.task_title(task_id, current_session(request))
            if task_id is not None and can_write(request) and sees(request, TASKS_APP)
            else None
        )
        if task_id is None or title is None:
            raise StarletteHTTPException(status_code=404)
        return task_id, title

    def task_type(self) -> str:
        return self.config.task_type or (
            self.devops.work_item_type if self.devops is not None else ""
        )

    def due_required(self, project: str) -> bool:
        """Verlangt Azure DevOps im Projekt das Feld der Fälligkeit? Gemerkt wie die Hierarchie.

        Lässt sich das nicht lesen, gilt die Fälligkeit als freiwillig; fehlt sie dann doch,
        lehnt Azure DevOps die Aufgabe mit eigener Meldung ab.
        """
        due_field = self.due_field
        if self.client is None or not due_field:
            return False
        known = self.due_known.get(project)
        now = time.monotonic()
        if known is not None and now < known[0]:
            return known[1]
        try:
            fields = self.client.type_fields(project, self.task_type())
        except AzureDevOpsError:
            return False
        required = any(
            item.get("alwaysRequired") is True
            and str(item.get("referenceName", "")).casefold() == due_field.casefold()
            for item in fields
        )
        self.due_known[project] = (now + self.config.cache_minutes * 60, required)
        return required
