"""Aufgaben: Meine Aufgaben, Sachgebiets-Board und Archiv."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from ... import paging
from ...ui.kit import SessionDep, can_write
from ..due import DUE_GROUPS, due_key
from ..models import ARCHIVE_DAYS, STATUS_DONE, STATUS_TITLES, Task
from ..options import CONTENT_BOTH, CONTENT_TASKS, CONTENT_TICKETS, CONTENTS, with_tickets
from .common import ARCHIVE_PAGE_SIZE, VIEW_KANBAN, VIEW_LIST, VIEW_ROWS
from .context import TasksContext
from .own_tickets import mixed_groups, own_view, ticket_columns


@dataclass(frozen=True)
class Group:
    key: str
    title: str
    tasks: list[Task]


@dataclass(frozen=True)
class Row:
    """Eine Zeile des Boards: eine verantwortliche Person und ihre Aufgaben. ``person_id``
    None ist die Zeile „Ohne Verantwortlichen“; es gibt sie nur, solange solche Aufgaben
    da sind (Altbestand, gelöschter Benutzer)."""

    person_id: int | None
    label: str
    columns: dict[str, list[Task]]
    open_count: int
    overdue_count: int
    selectable: bool
    disabled: bool = False
    """Der Benutzer ist gesperrt; seine Aufgaben bleiben bei ihm und sind so gekennzeichnet."""


def group_by_due(tasks: list[Task], today: date) -> list[Group]:
    """Überfällig, Heute, Diese Woche (bis Sonntag), Später, ohne Datum (``due.py``)."""
    buckets: dict[str, list[Task]] = {key: [] for key, _ in DUE_GROUPS}
    for task in tasks:
        buckets[due_key(task.due_on, today)].append(task)
    return [Group(key, title, buckets[key]) for key, title in DUE_GROUPS]


def create_router(ctx: TasksContext) -> APIRouter:
    router = APIRouter()
    repository = ctx.repository
    render = ctx.render

    @router.get("/", response_class=HTMLResponse)
    def mine(request: Request, session: SessionDep, view: str = "") -> Response:
        today = ctx.today()
        mode = VIEW_KANBAN if view == VIEW_KANBAN else VIEW_LIST
        tasks = repository.for_assignee(session.user.id)
        # Seit 3.63.0: Kanban nur mit den eigenen Aufgaben. Wie im Sachgebiet stehen erledigte
        # noch ARCHIVE_DAYS Tage in der letzten Spalte.
        columns: dict[str, list[Task]] = {}
        if mode == VIEW_KANBAN:
            shown = repository.for_assignee_board(
                session.user.id, ctx.now() - timedelta(days=ARCHIVE_DAYS)
            )
            columns = {s: [t for t in shown if t.status == s] for s in STATUS_TITLES}
        # Eigener Abschnitt „Ich wirke mit“: eine Liste nach Fälligkeit, getrennt von den
        # eigenen Aufgaben.
        contributing = [entry.task for entry in repository.contributions(session.user.id)]
        # Was die Seite zeigt, wählt jeder oben selbst (options.py): Aufgaben, die eigenen
        # Tickets aus Azure DevOps oder beides. Ohne Anbindung gibt es die Wahl nicht, und
        # gefragt wird Azure DevOps nur, wenn die Wahl Tickets enthält.
        source = ctx.own_tickets
        content = ctx.options.content(session.user.id) if source else CONTENT_TASKS
        own = source(session.user.id) if source and with_tickets(content) else None
        tickets = own_view(own, today)
        both = content == CONTENT_BOTH
        shown = (0 if content == CONTENT_TICKETS else len(tasks)) + len(tickets.rows)
        return render(
            request,
            "mine.html",
            session,
            groups=group_by_due(tasks, today),
            total=shown,
            task_total=len(tasks),
            contributing=contributing,
            view=mode,
            columns=columns,
            done_title=STATUS_TITLES[STATUS_DONE],
            own_available=source is not None,
            content=content,
            contents=CONTENTS,
            own=own,
            tickets=tickets,
            mixed=mixed_groups(tasks, tickets.rows, today) if both and mode == VIEW_LIST else [],
            ticket_columns=(
                ticket_columns(tickets.rows, ctx.settings.tasks_ticket_states)
                if both and mode == VIEW_KANBAN
                else {}
            ),
        )

    @router.get("/board", response_class=HTMLResponse)
    def board(
        request: Request, session: SessionDep, team: str = "", view: str = "", blocked: str = ""
    ) -> Response:
        teams = ctx.visible_teams()
        wanted = " ".join(team.split()).casefold()
        chosen = next((t for t in teams if t.casefold() == wanted), teams[0] if teams else "")
        mode = VIEW_KANBAN if view == VIEW_KANBAN else VIEW_ROWS
        today = ctx.today()
        tasks = (
            repository.for_team(chosen, ctx.now() - timedelta(days=ARCHIVE_DAYS)) if chosen else []
        )
        # Seit 3.65.0: Filter „nur blockierte“; die Zahl gilt für das ganze Sachgebiet.
        blocked_count = sum(1 for t in tasks if t.blocked)
        if blocked == "1":
            tasks = [t for t in tasks if t.blocked]
        columns = {status: [t for t in tasks if t.status == status] for status in STATUS_TITLES}
        people = ctx.people()
        rows: list[Row] = []
        if chosen:
            assigned = {t.assignee_id for t in tasks if t.assignee_id is not None}
            if any(t.assignee_id is None for t in tasks):
                rows.append(_row(None, "Ohne Verantwortlichen", tasks, today, False))
            for person in people:
                selectable = person.selectable_in(chosen)
                if not selectable and person.id not in assigned:
                    continue
                rows.append(
                    _row(person.id, person.label, tasks, today, selectable, person.disabled)
                )
        return render(
            request,
            "board.html",
            session,
            teams=teams,
            team=chosen,
            view=mode,
            columns=columns,
            rows=rows,
            only_blocked=blocked == "1",
            blocked_count=blocked_count,
            candidates=ctx.candidates(chosen) if chosen else [],
            done_title=STATUS_TITLES[STATUS_DONE],
            # Seit 3.51.0: Die Leitung des Sachgebiets weist zu wie die Rolle „Benutzer“.
            can_write=can_write(request) or bool(chosen and session.user.leads(chosen)),
            may_load=bool(chosen) and session.user.leads(chosen),
        )

    @router.get("/archive", response_class=HTMLResponse)
    def archive(request: Request, session: SessionDep, q: str = "", page: str = "") -> Response:
        cutoff = ctx.now() - timedelta(days=ARCHIVE_DAYS)
        query = " ".join(q.split())[:200]
        total, _ = repository.archive(cutoff, query, 0, 0)
        current = paging.paginate(total, page, ARCHIVE_PAGE_SIZE)
        _, tasks = repository.archive(cutoff, query, current.start, ARCHIVE_PAGE_SIZE)
        return render(
            request,
            "archive.html",
            session,
            tasks=tasks,
            page=current,
            q=query,
            page_url=lambda n: paging.page_url({"q": query}, n),
        )

    return router


def _row(
    person_id: int | None,
    label: str,
    tasks: list[Task],
    today: date,
    selectable: bool,
    disabled: bool = False,
) -> Row:
    own = [t for t in tasks if t.assignee_id == person_id]
    return Row(
        person_id=person_id,
        label=label,
        columns={status: [t for t in own if t.status == status] for status in STATUS_TITLES},
        open_count=sum(1 for t in own if not t.is_done),
        overdue_count=sum(1 for t in own if t.overdue(today)),
        selectable=selectable,
        disabled=disabled,
    )
