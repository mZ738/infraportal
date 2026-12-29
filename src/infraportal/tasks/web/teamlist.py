"""Aufgaben: ein Team als Liste mit Filtern und Sammeländerung.

Die Liste zeigt dieselben Aufgaben wie das Board. Ablauf der Sammeländerung:
``infraportal/bulkedit.py``; hier steht, welche Felder gehen, was übersprungen wird und wie
geschrieben wird. Gespeichert wird über ``TaskRepository.update_many``, also nach denselben Regeln
wie im Formular der Aufgabe.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import date, timedelta
from typing import cast

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

from ... import bulkedit, paging
from ...bulkedit import BulkField, BulkList, Change, Item, Row
from ...dates import format_day, parse_day
from ...fielderrors import FormError
from ...repository import Session
from ...team_term import TERM
from ...ui.kit import SessionDep, can_write
from .. import mentions
from ..models import ARCHIVE_DAYS, PRIORITY_TITLES, STATUS_TITLES, Person, Task, TaskInput
from .common import PREFIX, digits
from .context import TasksContext

PAGE_SIZE = 100
FILTERS = ("team", "status", "person", "priority", "overdue", "q")
NOBODY_KEY = "ohne"
"""Wert des Filters „Verantwortlich“ für Aufgaben ohne verantwortliche Person."""

FIELD_ASSIGNEE = "assignee"
FIELD_DUE = "due_on"
FIELD_PRIORITY = "priority"
FIELD_STATUS = "status"


def _clean(raw: str) -> str:
    return " ".join(raw.split())[:200]


@dataclass(frozen=True)
class Wanted:
    """Die gewählten Filter; unbekannte Werte zählen wie „alle“."""

    status: str = ""
    person: str = ""
    priority: str = ""
    overdue: bool = False
    q: str = ""

    @classmethod
    def of(cls, raw: Mapping[str, str]) -> Wanted:
        status, priority = raw.get("status", ""), raw.get("priority", "")
        person = raw.get("person", "")
        return cls(
            status=status if status in STATUS_TITLES else "",
            person=person if person == NOBODY_KEY or digits(person) is not None else "",
            priority=priority if priority in PRIORITY_TITLES else "",
            overdue=raw.get("overdue") == "1",
            q=_clean(raw.get("q", "")),
        )

    def query(self, team: str) -> dict[str, str]:
        """Für Adressen und die Sammeländerung."""
        return {
            "team": team,
            "status": self.status,
            "person": self.person,
            "priority": self.priority,
            "overdue": "1" if self.overdue else "",
            "q": self.q,
        }

    def fits(self, task: Task, today: date) -> bool:
        assignee = NOBODY_KEY if task.assignee_id is None else str(task.assignee_id)
        text = " ".join((f"#{task.id}", task.title, task.description, task.tenants))
        return (
            (not self.status or task.status == self.status)
            and (not self.person or assignee == self.person)
            and (not self.priority or task.priority == self.priority)
            and (not self.overdue or task.overdue(today))
            and self.q.casefold() in " ".join(text.split()).casefold()
        )


def _key_of(titles: Mapping[str, str], value: str) -> str | None:
    """Schlüssel zu einem Titel („in Arbeit“ → „in_arbeit“), ohne Groß- und Kleinschreibung."""
    wanted = value.casefold()
    return next((key for key, title in titles.items() if title.casefold() == wanted), None)


def create_router(ctx: TasksContext) -> APIRouter:
    router = APIRouter()
    repository = ctx.repository

    def team_of(raw: str) -> str:
        teams = ctx.visible_teams()
        wanted = _clean(raw).casefold()
        return next((t for t in teams if t.casefold() == wanted), teams[0] if teams else "")

    def tasks_of(team: str, wanted: Wanted) -> list[Task]:
        if not team:
            return []
        today = ctx.today()
        found = repository.for_team(team, ctx.now() - timedelta(days=ARCHIVE_DAYS))
        return [task for task in found if wanted.fits(task, today)]

    def fields(people: Callable[[], list[str]]) -> tuple[BulkField, ...]:
        return (
            BulkField(
                FIELD_ASSIGNEE,
                "Verantwortlich",
                required=True,
                choices=people,
                hint="Name aus der Vorschlagsliste",
            ),
            BulkField(FIELD_DUE, "Fällig am", hint="TT.MM.JJJJ; leer = ohne Fälligkeit"),
            BulkField(
                FIELD_PRIORITY,
                "Priorität",
                required=True,
                choices=lambda: list(PRIORITY_TITLES.values()),
            ),
            BulkField(
                FIELD_STATUS,
                "Status",
                required=True,
                choices=lambda: list(STATUS_TITLES.values()),
            ),
        )

    def names_in(team: str) -> list[str]:
        """Wählbare Personen des Teams, so geschrieben, dass sie eindeutig sind."""
        names = mentions.handles(ctx.people())
        return [names[person.id] for person in ctx.candidates(team)]

    @router.get("/list", response_class=HTMLResponse)
    def team_list(
        request: Request,
        session: SessionDep,
        team: str = "",
        status: str = "",
        person: str = "",
        priority: str = "",
        overdue: str = "",
        q: str = "",
        page: str = "",
    ) -> Response:
        chosen = team_of(team)
        wanted = Wanted.of(
            {
                "status": status, "person": person, "priority": priority,
                "overdue": overdue, "q": q,
            }
        )  # fmt: skip
        everything = tasks_of(chosen, Wanted())
        today = ctx.today()
        tasks = [task for task in everything if wanted.fits(task, today)]
        current = paging.paginate(len(tasks), page, PAGE_SIZE)
        assigned = {task.assignee_id for task in everything}
        query = wanted.query(chosen)
        may_edit = bool(chosen) and ctx.may_team(request, session, chosen)
        return ctx.render(
            request,
            "list.html",
            session,
            teams=ctx.visible_teams(),
            team=chosen,
            view="liste",
            wanted=wanted,
            nobody_key=NOBODY_KEY,
            persons=[
                p for p in ctx.people() if p.id in assigned or (chosen and p.selectable_in(chosen))
            ],
            has_nobody=None in assigned,
            tasks=tasks[current.start : current.start + PAGE_SIZE],
            page=current,
            filters={key: value for key, value in query.items() if value},
            narrowed=wanted != Wanted(),
            bulk_fields=fields(lambda: names_in(chosen)),
            page_url=lambda n: paging.page_url(query, n),
            # Die Leitung schreibt in ihrem Team wie die Rolle „Benutzer“.
            can_write=may_edit,
            may_load=bool(chosen) and session.user.leads(chosen),
        )

    @router.post("/list/bulk", response_class=HTMLResponse)
    async def list_bulk(request: Request, session: SessionDep) -> Response:
        outcome: list[BackgroundTask | None] = []

        def target() -> BulkList:
            return _bulk_list(request, session, outcome)

        response = await bulkedit.run(
            request, session, await run_in_threadpool(target), ctx.render, ctx.note
        )
        if outcome:
            response.background = outcome[0]
        return response

    def _bulk_list(
        request: Request, session: Session, outcome: list[BackgroundTask | None]
    ) -> BulkList:
        people = ctx.people()
        names = mentions.handles(people)
        by_id: dict[int, Person] = {person.id: person for person in people}
        picked: dict[int, Task] = {}

        def hits(filters: dict[str, str]) -> list[tuple[int, object]]:
            tasks = tasks_of(team_of(filters.get("team", "")), Wanted.of(filters))
            return [(task.id, task) for task in tasks]

        def new_values(change: Change) -> dict[str, object]:
            """Der neue Wert als Feld von ``TaskInput``; ein Fehler steht am Wert."""
            key, value = change.field.key, change.value
            if key == FIELD_ASSIGNEE:
                person_id = mentions.resolve(value, people)
                if person_id is None:
                    raise FormError.one(
                        "value", f"„{value}“ ist keine Person oder nicht eindeutig; bitte eine"
                        " aus der Vorschlagsliste wählen",
                    )  # fmt: skip
                return {"assignee_id": person_id}
            if key == FIELD_DUE:
                try:
                    return {"due_on": parse_day(value) if value else None}
                except ValueError as exc:
                    raise FormError.one("value", str(exc)) from None
            titles = PRIORITY_TITLES if key == FIELD_PRIORITY else STATUS_TITLES
            chosen = _key_of(titles, value)
            if chosen is None:
                raise FormError.one("value", f"Möglich sind: {', '.join(titles.values())}")
            return {key: chosen}

        def check(change: Change) -> None:
            new_values(change)

        def shown(task: Task, key: str) -> str:
            if key == FIELD_ASSIGNEE:
                return names.get(task.assignee_id or 0, task.assignee_name)
            if key == FIELD_DUE:
                return format_day(task.due_on)
            if key == FIELD_PRIORITY:
                return PRIORITY_TITLES[task.priority]
            return STATUS_TITLES[task.status]

        def reason(task: Task, changed: Task) -> str:
            """Warum die Aufgabe nicht geht; dieselben Regeln wie im Formular."""
            if not ctx.may_edit(request, session, task):
                return f"{TERM.one} „{task.team}“ leitest du nicht"
            person = by_id.get(changed.assignee_id or 0)
            if changed.assignee_id != task.assignee_id and not (
                person and person.selectable_in(task.team)
            ):
                return f"im {TERM.one} {task.team} nicht wählbar"
            if changed.due_on != task.due_on:
                if changed.due_on is None and task.recurrence:
                    return "eine wiederkehrende Aufgabe braucht eine Fälligkeit"
                if changed.due_on and task.start_on and task.start_on > changed.due_on:
                    return f"der Beginn ({format_day(task.start_on)}) liegt nach der Fälligkeit"
            return ""

        def item(change: Change, raw: object) -> Item:
            task = cast(Task, raw)
            changed = replace(task, **new_values(change))  # type: ignore[arg-type]
            picked[task.id] = task
            return Item(
                task.id,
                f"#{task.id} {task.title}",
                shown(task, change.field.key),
                reason(task, changed),
                shown(changed, change.field.key),
                # Titel stehen nie im Änderungsprotokoll.
                audit=f"#{task.id}",
            )

        def write(change: Change, rows: list[Row]) -> None:
            values = new_values(change)
            successors = repository.update_many(
                [
                    (picked[row.id], replace(TaskInput.of(picked[row.id]), **values))  # type: ignore[arg-type]
                    for row in rows
                ],
                actor=session.user.username,
                now=ctx.now(),
                labels={person.id: person.label for person in people},
                actor_id=session.user.id,
                today=ctx.today(),
            )
            for task_id, successor in successors.items():
                ctx.note(
                    request, session, "Aufgabe: Folgeaufgabe anlegen", f"#{task_id} → #{successor}"
                )
            assignee = values.get("assignee_id")
            if isinstance(assignee, int) and rows:
                outcome.append(ctx.announce_many([row.id for row in rows], assignee, session))

        return BulkList(
            "Aufgaben",
            f"{PREFIX}/list/bulk",
            f"{PREFIX}/list",
            FILTERS,
            fields(
                lambda: sorted(
                    {n for t in ctx.visible_teams() for n in names_in(t)}, key=str.casefold
                )
            ),
            hits,
            item,
            write,
            check,
            may_write=lambda: can_write(request) or bool(session.user.lead_teams),
        )

    return router
