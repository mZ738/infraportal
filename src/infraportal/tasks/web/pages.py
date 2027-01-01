"""Aufgaben: anlegen, ansehen, bearbeiten und löschen."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from ... import edits, fielderrors, teamscope
from ...dates import field_day, format_day, parse_day
from ...repository import Session
from ...tasklinks import AFTER_FORM_CHOICES, ref_from
from ...team_term import TERM
from ...teams import check_team
from ...ui.kit import SessionDep, can_write, posted, require_write
from .. import mentions
from ..models import (
    AFTER_TITLES,
    MAX_CONTRIBUTORS,
    MAX_DESCRIPTION,
    MAX_TITLE,
    MAX_WAITING,
    PRIORITY_NORMAL,
    PRIORITY_TITLES,
    STATUS_OPEN,
    STATUS_TITLES,
    Person,
    Task,
    TaskInput,
)
from ..recurrence import RULE_FIELDS, first_due, recurrence_fields, recurrence_from, sets_day
from . import quick_forms
from .common import FIELD_TITLES, PREFIX, digits, recorded
from .context import TasksContext
from .edit_titles import people_value, task_titles

_FIELDS = (
    "title",
    "description",
    "team",
    "assignee",
    "status",
    "waiting_for",
    "due_on",
    "start_on",
    "priority",
    "tenants",
    "recurrence",
    *RULE_FIELDS,
    "template",
)
MAX_TENANTS = 2000
MAX_FORM_FIELDS = 300
"""Die festen Felder und je wählbarer Person ein Haken bei „Mitwirkende“."""


async def picked_contributors(request: Request) -> list[str]:
    """Die Haken bei „Mitwirkende“. ``posted`` hat das Formular schon gelesen und das
    CSRF-Token geprüft; Starlette merkt sich das gelesene Formular."""
    async with request.form(max_files=0, max_fields=MAX_FORM_FIELDS) as form:
        return [value for value in form.getlist("contributors") if isinstance(value, str)]


def clean_tenants(raw: str) -> str:
    """„A, B“ wie in den übrigen Anwendungen: getrimmt, ohne Doppelte."""
    seen: dict[str, str] = {}
    for part in raw.split(","):
        value = " ".join(part.split())
        if value:
            seen.setdefault(value.casefold(), value)
    return ", ".join(seen.values())


def clean_text(raw: str, limit: int) -> str:
    text = raw.replace("\r\n", "\n").strip()
    if len(text) > limit:
        raise ValueError(f"Höchstens {limit} Zeichen.")
    return text


def create_router(ctx: TasksContext) -> APIRouter:
    router = APIRouter()
    repository = ctx.repository
    render = ctx.render
    note = ctx.note
    load = ctx.load

    def choices_for(team: str) -> list[Person]:
        """Personen zur Auswahl: die des Sachgebiets; ist noch keines gewählt, jede Person aus
        einem Sachgebiet, das der Benutzer sieht."""
        if team:
            return ctx.candidates(team)
        return [
            person
            for person in ctx.people()
            if person.logged_in
            and not person.disabled
            and person.has_access
            and any(teamscope.allows(own) for own in person.teams)
        ]

    def form_page(
        request: Request,
        session: Session,
        *,
        task: Task | None,
        values: dict[str, str],
        picked: list[str],
        error: object = None,
        status_code: int = 200,
    ) -> Response:
        people = choices_for(values["team"])
        known = {p.id for p in people}
        current = None
        if task is not None and task.assignee_id is not None and task.assignee_id not in known:
            current = (task.assignee_id, task.assignee_name)
        # Mitwirkende, die nicht mehr wählbar sind, bleiben wie die verantwortliche Person
        # stehen, bis jemand den Haken entfernt.
        labels = ctx.labels()
        stale = [
            (uid, labels.get(uid, ""))
            for uid in (task.contributor_ids if task is not None else ())
            if uid not in known
        ]
        # Seit 3.63.0: Aufgabenvorlagen zur Wahl, nur beim Anlegen. Mit gewähltem Sachgebiet
        # die des Sachgebiets, sonst alle sichtbaren.
        preset = None
        if task is None:
            chosen = digits(values.get("template", ""))
            preset = ctx.presets.task(chosen) if chosen is not None else None
        return render(
            request,
            "task_form.html",
            session,
            task=task,
            presets=ctx.presets.tasks() if task is None else [],
            preset=preset,
            values=values,
            error=error,
            titles=FIELD_TITLES,
            people=people,
            current=current,
            picked=set(picked),
            stale=stale,
            max_contributors=MAX_CONTRIBUTORS,
            status_code=status_code,
        )

    def values_of(task: Task) -> dict[str, str]:
        return {
            "title": task.title,
            "description": task.description,
            "team": task.team,
            "assignee": str(task.assignee_id or ""),
            "contributors": people_value(task.contributor_ids),
            "status": task.status,
            "waiting_for": task.waiting_for,
            "due_on": format_day(task.due_on),
            "start_on": format_day(task.start_on),
            "priority": task.priority,
            "tenants": task.tenants,
            **recurrence_fields(task.recurrence),
            "template": "",
        }

    def validated(
        fields: dict[str, str],
        picked: list[str],
        task: Task | None,
        may_team: Callable[[str], bool],
    ) -> TaskInput:
        collector = fielderrors.Collector()
        title = description = team = waiting = ""
        assignee: int | None = None
        contributors: tuple[int, ...] = ()
        due = start = None
        with collector.field("title"):
            title = " ".join(fields["title"].split())
            if not title:
                raise ValueError("Bitte einen Titel angeben.")
            if len(title) > MAX_TITLE:
                raise ValueError(f"Höchstens {MAX_TITLE} Zeichen.")
        with collector.field("description"):
            description = clean_text(fields["description"], MAX_DESCRIPTION)
        with collector.field("team"):
            team = check_team(fields["team"])
            # Seit 3.51.0: Wer nur als Leitung schreibt, bleibt in seinen Sachgebieten.
            if not may_team(team):
                raise ValueError(f"Bitte ein {TERM.one} wählen, das du leitest.")
        with collector.field("assignee"):
            # Pflicht: jede Aufgabe hat eine
            # verantwortliche Person, auch eine aus dem Altbestand beim nächsten Speichern.
            if not fields["assignee"].strip():
                raise ValueError("Bitte die verantwortliche Person wählen.")
            assignee = digits(fields["assignee"])
            if assignee is None:
                raise ValueError("Bitte eine Person aus der Liste wählen.")
            unchanged = task is not None and task.assignee_id == assignee
            if team and not unchanged and all(p.id != assignee for p in ctx.candidates(team)):
                raise ValueError(f"Die Person ist im {TERM.one} {team} nicht wählbar.")
        with collector.field("contributors"):
            wanted = {digits(raw) for raw in picked}
            if None in wanted:
                raise ValueError("Bitte Personen aus der Liste wählen.")
            # Wer verantwortlich ist, wirkt nicht zusätzlich mit: Der Haken fällt weg.
            chosen = {uid for uid in wanted if uid is not None and uid != assignee}
            if len(chosen) > MAX_CONTRIBUTORS:
                raise ValueError(f"Höchstens {MAX_CONTRIBUTORS} Mitwirkende je Aufgabe.")
            before = set(task.contributor_ids) if task is not None else set()
            new = chosen - before
            if team and new - {p.id for p in ctx.candidates(team)}:
                raise ValueError(f"Nicht jede gewählte Person ist im {TERM.one} {team} wählbar.")
            contributors = tuple(sorted(chosen))
        status = fields["status"] if fields["status"] in STATUS_TITLES else STATUS_OPEN
        with collector.field("waiting_for"):
            waiting = " ".join(fields["waiting_for"].split())
            if len(waiting) > MAX_WAITING:
                raise ValueError(f"Höchstens {MAX_WAITING} Zeichen.")
        recurrence = ""
        with collector.field("recurrence"):
            recurrence = recurrence_from(fields)
        with collector.field("due_on"):
            due = parse_day(fields["due_on"]) if fields["due_on"].strip() else None
            if due is None and sets_day(recurrence):
                due = first_due(recurrence, ctx.today())
            if recurrence and due is None:
                raise ValueError(
                    "Eine wiederkehrende Aufgabe braucht eine Fälligkeit: bitte ein Datum"
                    " angeben oder die Wiederholung auf „keine“ stellen."
                )
        with collector.field("start_on"):
            start = parse_day(fields["start_on"]) if fields["start_on"].strip() else None
            if start is not None and due is not None and start > due:
                raise ValueError("Der Beginn liegt nach der Fälligkeit.")
        priority = fields["priority"] if fields["priority"] in PRIORITY_TITLES else PRIORITY_NORMAL
        tenants = ""
        with collector.field("tenants"):
            tenants = clean_tenants(fields["tenants"])
            if len(tenants) > MAX_TENANTS:
                raise ValueError(f"Höchstens {MAX_TENANTS} Zeichen.")
        collector.raise_if_any()
        return TaskInput(
            title=title,
            team=team,
            description=description,
            assignee_id=assignee,
            status=status,
            waiting_for=waiting,
            due_on=due,
            priority=priority,
            tenants=tenants,
            recurrence=recurrence,
            start_on=start,
            contributor_ids=contributors,
        )

    def redisplay(fields: dict[str, str]) -> dict[str, str]:
        return {
            **fields,
            "due_on": field_day(fields["due_on"]),
            "start_on": field_day(fields["start_on"]),
        }

    def require_create(request: Request, session: Session) -> None:
        if not ctx.may_create(request, session):
            raise StarletteHTTPException(status_code=403)

    def require_edit(request: Request, session: Session, task: Task) -> None:
        if not ctx.may_edit(request, session, task):
            raise StarletteHTTPException(status_code=403)

    @router.get("/new", response_class=HTMLResponse)
    def new_form(
        request: Request,
        session: SessionDep,
        team: str = "",
        ref: str = "",
        template: str = "",
    ) -> Response:
        require_create(request, session)
        allowed = {t.casefold(): t for t in ctx.visible_teams()}
        wanted = " ".join(team.split())[:200]
        preset = allowed.get(wanted.casefold(), wanted if teamscope.allows(wanted) else "")
        values: dict[str, str] = dict.fromkeys(_FIELDS, "")
        values.update(
            team=preset, status=STATUS_OPEN, priority=PRIORITY_NORMAL, **recurrence_fields("")
        )
        # „Aufgabe anlegen“ auf der Seite eines Eintrags (Stufe 3): Verweis in der Beschreibung.
        # Nur ein gültiger Verweis; den Namen zeigt die Aufgabe erst dem, der ihn sehen darf.
        origin = ref_from(ref)
        if origin is not None:
            values["description"] = origin.token
        # Seit 3.63.0: Eine Aufgabenvorlage belegt das Formular vor, auch das Sachgebiet. Eine
        # Vorlage, die der Benutzer nicht sieht, gibt es für ihn nicht.
        wanted_preset = digits(template)
        found = ctx.presets.task(wanted_preset) if wanted_preset is not None else None
        if found is not None:
            preset = found.team
            values.update(
                team=found.team,
                title=found.title,
                priority=found.priority,
                tenants=found.tenants,
                **recurrence_fields(found.recurrence),
                template=str(found.id),
            )
            if found.description:
                values["description"] = found.description
            if found.due_days is not None:
                values["due_on"] = format_day(ctx.today() + timedelta(days=found.due_days))
            elif found.due_from_rule:
                values["due_on"] = format_day(first_due(found.recurrence, ctx.today()))
        # Vorgabe: Verantwortlich ist, wer anlegt, wenn er dort
        # wählbar ist. Sonst bleibt die Wahl offen und das Formular verlangt sie.
        if any(person.id == session.user.id for person in choices_for(preset)):
            values["assignee"] = str(session.user.id)
        return form_page(request, session, task=None, values=values, picked=[])

    @router.post("/new", response_class=HTMLResponse)
    async def new(request: Request, session: SessionDep) -> Response:
        require_create(request, session)
        fields = await posted(request, session, *_FIELDS, max_fields=MAX_FORM_FIELDS)
        picked = await picked_contributors(request)

        def handle() -> Response:
            try:
                data = validated(
                    fields, picked, None, lambda team: ctx.may_team(request, session, team)
                )
            except fielderrors.FormError as exc:
                return form_page(
                    request,
                    session,
                    task=None,
                    values=redisplay(fields),
                    picked=picked,
                    error=exc,
                    status_code=400,
                )
            # Seit 3.63.0: Punkte aus der Checklisten-Vorlage, auf die die Aufgabenvorlage
            # verweist. Die Vorlage gilt für ihr Sachgebiet: Wurde es im Formular geändert,
            # kommt die Checkliste nicht mit.
            chosen = digits(fields["template"])
            used = ctx.presets.task(chosen) if chosen is not None else None
            items: tuple[str, ...] = ()
            if (
                used is not None
                and used.checklist_id is not None
                and used.team.casefold() == data.team.casefold()
            ):
                checklist = ctx.presets.checklist(used.checklist_id)
                items = checklist.items if checklist is not None else ()
            task_id = repository.create(
                data,
                actor=session.user.username,
                now=ctx.now(),
                actor_id=session.user.id,
                today=ctx.today(),
                items=items,
            )
            origin = f", Vorlage „{used.name}“" if used is not None else ""
            note(request, session, "Aufgabe anlegen", f"#{task_id} ({data.team}){origin}")
            return RedirectResponse(
                f"{PREFIX}/{task_id}?msg={'added_preset' if items else 'added'}",
                status_code=303,
                background=ctx.announce(task_id, None, session, data.contributor_ids or ()),
            )

        return await run_in_threadpool(handle)

    @router.get("/{task_id}", response_class=HTMLResponse)
    def detail(request: Request, task_id: int, session: SessionDep) -> Response:
        # ?edit=<Punkt>: der Punkt der Checkliste, dessen Text gerade im Feld steht.
        return task_view(
            request, session, task_id, editing=digits(request.query_params.get("edit", ""))
        )

    def task_view(
        request: Request,
        session: Session,
        task_id: int,
        *,
        error: edits.EditConflictError | None = None,
        tab: str = "",
        editing: int | None = None,
    ) -> Response:
        """Die Seite der Aufgabe; ``error``: Eines ihrer Formulare wurde nicht gespeichert."""
        task = load(task_id)
        people = ctx.candidates(task.team)
        # Wiederkehrende Aufgaben (Stufe 4): Vorgängerin und Folgeaufgabe, soweit sichtbar.
        previous = repository.get(task.follows_id) if task.follows_id is not None else None
        successor = repository.successor(task.id) if task.recurred_at is not None else None
        tickets = ctx.tickets_of(task.id) if ctx.tickets_of is not None else []
        noted_tickets = repository.noted_tickets(task.id)
        # Seit 3.55.0: Typ, Status, Mandant und Zuweisung, wie die Anwendung Tickets sie zeigt.
        numbers = [t.work_item_id for t in tickets] + [t.number for t in noted_tickets]
        if task.blocked_ticket is not None:
            numbers.append(task.blocked_ticket)
        facts = ctx.ticket_facts(numbers) if ctx.ticket_facts is not None and numbers else {}
        # Seit 3.59.0: Punkte, die an ein Ticket gebunden sind, mit dessen Zustand abgleichen
        # (sonst alle fünf Minuten im Hintergrund, ticketsync.py). Danach neu lesen.
        if facts and task.ticket_items and not task.is_done:
            closed = {number: found.closed for number, found in facts.items()}
            if repository.sync_ticket_items(
                closed, now=ctx.now(), task_id=task.id, today=ctx.today()
            ):
                task = load(task_id)
        # Seit 3.70.0: Wartet die Blockade auf ein erledigtes Ticket, gleich aufheben.
        if facts and task.blocked_ticket is not None and not task.is_done:
            closed = {number: found.closed for number, found in facts.items()}
            if repository.release_tickets(closed, now=ctx.now(), task_id=task.id) or (
                closed.get(task.blocked_ticket)
            ):
                task = load(task_id)
        checklist = repository.checklist(task.id)
        # Seit 3.65.0: Aufgaben, von denen die Blockade abhängt, soweit die Person sie sieht.
        blockers = [b for b in map(repository.get, task.blocker_ids) if b is not None]
        return render(
            request,
            "task.html",
            session,
            task=task,
            blockers=blockers,
            hidden_blockers=len(task.blocker_ids) - len(blockers),
            checklist=checklist,
            editing=editing,
            form_marks=quick_forms.form_marks(task, checklist, editing),
            error=error,
            drafts=error.values if error else {},
            front=tab or request.query_params.get("tab", ""),
            comments=repository.comments(task.id),
            events=repository.events(task.id),
            people=people,
            handles=mentions.handles(people),
            # Seit 3.63.0: Checklisten-Vorlagen des Sachgebiets zum Einfügen.
            checklist_presets=ctx.presets.checklists(task.team),
            previous=previous,
            successor=successor,
            # Seit 3.51.0: Die Leitung des Sachgebiets schreibt wie die Rolle „Benutzer“;
            # löschen bleibt der Rolle vorbehalten.
            can_write=ctx.may_edit(request, session, task),
            can_delete=can_write(request),
            may_status=ctx.may_status(request, session, task),
            may_work=ctx.may_work(request, session, task),
            tickets=tickets,
            ticket_form=ctx.ticket_form(session, task),
            # Seit 3.51.0: von Hand vermerkte Tickets, nur mit ihrer Nummer.
            noted_tickets=noted_tickets,
            ticket_digits=ctx.ticket_digits,
            ticket_url=ctx.ticket_url or (lambda number: ""),
            ticket_facts=facts or {},
            after_titles=AFTER_TITLES,
            after_choices=AFTER_FORM_CHOICES,
            facts_on=ctx.ticket_facts is not None,
            facts_failed=facts is None,
            status_code=error.status_code if error else 200,
        )

    router.include_router(quick_forms.create_router(ctx, task_view))

    @router.get("/{task_id}/edit", response_class=HTMLResponse)
    def edit_form(request: Request, task_id: int, session: SessionDep) -> Response:
        require_create(request, session)
        task = load(task_id)
        require_edit(request, session, task)
        picked = [str(uid) for uid in task.contributor_ids]
        values = edits.marked(values_of(task))
        return form_page(request, session, task=task, values=values, picked=picked)

    @router.post("/{task_id}/edit", response_class=HTMLResponse)
    async def edit(request: Request, task_id: int, session: SessionDep) -> Response:
        require_create(request, session)
        fields = await posted(request, session, *_FIELDS, edits.SEEN, max_fields=MAX_FORM_FIELDS)
        picked = await picked_contributors(request)

        def handle() -> Response:
            task = load(task_id)
            require_edit(request, session, task)
            try:
                data = validated(
                    fields, picked, task, lambda team: ctx.may_team(request, session, team)
                )
            except fielderrors.FormError as exc:
                return form_page(
                    request,
                    session,
                    task=task,
                    values=redisplay(fields),
                    picked=picked,
                    error=exc,
                    status_code=400,
                )
            labels = ctx.labels()
            sent = {**redisplay(fields), "contributors": people_value(data.contributor_ids or ())}
            try:
                with edits.guard(
                    ctx.database,
                    f"tasks/task/{task_id}",
                    lambda: values_of(load(task_id)),
                    sent,
                    task_titles(labels),
                    session,
                ):
                    # Neu laden: update schreibt Status, Personen und Fälligkeit als Unterschied
                    # zu diesem Stand in den Verlauf.
                    task = load(task_id)
                    successor = repository.update(
                        task,
                        data,
                        actor=session.user.username,
                        now=ctx.now(),
                        labels=labels,
                        actor_id=session.user.id,
                        today=ctx.today(),
                    )
            except edits.EditConflictError as exc:
                return form_page(
                    request,
                    session,
                    task=load(task_id),
                    values=exc.values,
                    picked=exc.values["contributors"].split(),
                    error=exc,
                    status_code=exc.status_code,
                )
            note(request, session, "Aufgabe bearbeiten", f"#{task.id} ({data.team})")
            if successor is not None:
                note(
                    request,
                    session,
                    "Aufgabe: Folgeaufgabe anlegen",
                    f"#{task.id} → #{successor}",
                )
            return RedirectResponse(
                f"{PREFIX}/{task.id}?msg={'recurred' if successor is not None else 'saved'}",
                status_code=303,
                background=ctx.announce(
                    task.id,
                    task.assignee_id,
                    session,
                    sorted(set(data.contributor_ids or ()) - set(task.contributor_ids)),
                ),
            )

        return await run_in_threadpool(handle)

    @router.get("/{task_id}/delete", response_class=HTMLResponse)
    def delete_confirm(request: Request, task_id: int, session: SessionDep) -> Response:
        require_write(request)
        task = load(task_id)
        return render(request, "confirm_delete.html", session, task=task)

    @router.post("/{task_id}/delete")
    async def delete(request: Request, task_id: int, session: SessionDep) -> Response:
        require_write(request)
        await posted(request, session)

        def handle() -> Response:
            task = load(task_id)
            # Seit 3.71.0: der Eintrag in der Transaktion der Löschung.
            with recorded(note, request, session, "Aufgabe löschen", f"#{task.id} ({task.team})"):
                repository.delete(task.id)
            return RedirectResponse(f"{PREFIX}/board?msg=deleted", status_code=303)

        return await run_in_threadpool(handle)

    return router
