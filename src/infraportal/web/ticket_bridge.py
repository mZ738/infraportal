"""Verbindet die Anwendungen Aufgaben und Tickets (ausgelagert aus apps.py, 3.59.0).

Die Anwendungen dürfen einander nicht importieren (``pyproject.toml``, Vertrag „anwendungen“).
Dieses Modul der Oberfläche reicht der einen, was sie von der anderen braucht: den Titel der
Aufgabe für das Ticket-Formular, den Vermerk eines neuen Tickets an der Aufgabe und die Tickets
einer Aufgabe für ihre Seite.
"""

from __future__ import annotations

from ..config import Settings
from ..db import Database, utc_now
from ..repository import Session
from ..tasklinks import RefNames, TaskTicket, after_choice
from ..tasks.repository import TaskRepository
from ..tickets.repository import TicketRepository


class TaskTicketBridge:
    """``tasks`` ist None, wenn die Anwendung Aufgaben abgeschaltet ist."""

    def __init__(
        self, settings: Settings, database: Database, tasks: TaskRepository | None
    ) -> None:
        self._settings = settings
        self._database = database
        self._tasks = tasks

    def title(self, task_id: int, session: Session) -> str | None:
        """Titel für den Hinweis im Ticket-Formular: Verweise als Namen, nach seinen Rechten."""
        found = self._tasks.get(task_id) if self._tasks else None
        if found is None:
            return None
        user = session.user
        names = RefNames(
            self._database, lambda app: self._settings.is_enabled(app) and user.can_use(app)
        )
        return names.plain(found.title)

    def ticketed(
        self, task_id: int, number: int, session: Session, title: str, as_item: bool, after: str
    ) -> bool:
        """Ein Ticket entstand aus einer Aufgabe: Kommentar des Portals und Verlauf dort; seit
        3.59.0 auf Wunsch als Punkt der Checkliste, mit der Auswahl, was danach geschieht."""
        if self._tasks is None:
            return False
        now = utc_now()
        actor = session.user.username
        if not self._tasks.note_ticket(
            task_id, number, actor=actor, by=session.user.label, now=now
        ):
            return False
        self._tasks.ticket_options(
            task_id,
            number,
            title,
            as_item=as_item,
            after=after_choice(after),
            actor=actor,
            now=now,
        )
        return True

    def tickets_of(self, task_id: int) -> list[TaskTicket]:
        devops = self._settings.azure_devops
        return [
            TaskTicket(
                order.work_item_id,
                devops.work_item_url(order.project, order.work_item_id) if devops else "",
                order.created_at,
                order.username,
            )
            for order in TicketRepository(self._database).for_task(task_id)
        ]

    def url(self, number: int) -> str:
        """Adresse eines von Hand vermerkten Tickets; das Projekt ist dort nicht bekannt."""
        devops = self._settings.azure_devops
        return devops.work_item_url_without_project(number) if devops else ""
