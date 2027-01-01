"""Die Checkliste und ihre Punkte: Liste, Formular, Status und Löschen."""

from __future__ import annotations

from collections.abc import Mapping

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from ... import edits
from ...fielderrors import FormError
from ...repository import Session
from ...ui.kit import SessionDep, posted, recorded, require_write
from .. import forms
from ..models import NO_SYSTEM, STATUS_DONE, STATUS_TITLES, Item
from .common import PREFIX, known_list, known_system, list_url, system_title, systems_for
from .context import WebContext


def _target(item: Item, lists: Mapping[str, str]) -> str:
    name = lists.get(item.checklist, item.checklist)
    return f"{name}, {system_title(item.system_key)}: {item.title} (#{item.id})"


def create_router(ctx: WebContext) -> APIRouter:
    repository = ctx.repository
    router = APIRouter()

    def load(item_id: int) -> Item:
        item = repository.get(item_id)
        if item is None:
            raise StarletteHTTPException(status_code=404)
        return item

    @router.get("/", response_class=HTMLResponse)
    def overview(request: Request, session: SessionDep) -> Response:
        checklist = known_list(request.query_params.get("list", ""), repository.lists())
        descending = request.query_params.get("dir") == "desc"
        choices = ctx.system_choices()
        system = known_system(request.query_params.get("system", ""), choices)
        systems = systems_for(checklist, choices, repository.assignments(), repository.counts())
        if not checklist or system not in (*systems, NO_SYSTEM):
            system = ""  # gehört zur anderen Checkliste, etwa nach dem Wechsel der Liste
        items = repository.items(checklist, system, descending=descending) if system else []
        return ctx.render(
            request,
            "list.html",
            session,
            checklist=checklist,
            system=system,
            systems=systems,
            without_system=repository.without_system(),
            descending=descending,
            items=items,
            done=sum(item.status == STATUS_DONE for item in items),
            tasks=ctx.tasks_of(request, {i.task_id for i in items if i.task_id is not None}),
            ticket_url=ctx.ticket_url,
        )

    def form(
        request: Request,
        session: Session,
        item: Item | None,
        values: dict[str, str],
        error: FormError | None = None,
    ) -> Response:
        people = repository.people()
        # Wer eingetragen, aber nicht mehr wählbar ist (gesperrt, Rolle entzogen), bleibt sichtbar.
        former = (
            item
            if item and item.assignee_id and all(p.id != item.assignee_id for p in people)
            else None
        )
        return ctx.render(
            request,
            "form.html",
            session,
            item=item,
            values=values,
            error=error,
            people=people,
            former=former,
            systems=systems_for(
                known_list(values["checklist"], repository.lists()),
                ctx.system_choices(),
                repository.assignments(),
                repository.counts(),
            ),
            status_code=getattr(error, "status_code", 400) if error else 200,
        )

    def form_titles(item: Item, lists: Mapping[str, str]) -> edits.Fields:
        people = {str(person.id): person.label for person in repository.people()}
        if item.assignee_id is not None:
            people.setdefault(str(item.assignee_id), item.assignee_name)
        return {
            "checklist": edits.Field("Checkliste", lists),
            "system": "System",
            "title": "Punkt",
            "status": edits.Field("Status", STATUS_TITLES),
            "assignee": edits.Field("Verantwortlich", {"": "niemand", **people}),
            "due_on": "Finales Datum",
            "ticket": "Ticket",
            "description": "Beschreibung",
            "tenants": "Mandant",
            "task": "Aufgabe",
        }

    @router.get("/new", response_class=HTMLResponse)
    def new(request: Request, session: SessionDep) -> Response:
        require_write(request)
        checklist = known_list(request.query_params.get("list", ""), repository.lists())
        system = known_system(request.query_params.get("system", ""), ctx.system_choices())
        return form(request, session, None, forms.values_of(None, checklist, system))

    def stored(item_id: int) -> dict[str, str]:
        item = load(item_id)
        return forms.values_of(item, item.checklist)

    async def save(request: Request, session: Session, item_id: int | None) -> Response:
        require_write(request)
        values = await posted(request, session, *forms.FIELDS, edits.SEEN, max_fields=12)

        def handle() -> Response:
            item = load(item_id) if item_id is not None else None
            lists = repository.lists()
            try:
                data = forms.parse(
                    values,
                    item,
                    [person.id for person in repository.people()],
                    lambda number: number in ctx.tasks_of(request, [number]),
                    lists,
                    ctx.system_choices(),
                    repository.assignments(),
                )
            except FormError as exc:
                return form(request, session, item, forms.shown(values), exc)
            target = f"{lists[data.checklist]}, {data.system}: {data.title}"
            action = "SAP-Package-Punkt ändern" if item else "SAP-Package-Punkt anlegen"
            if item is None:
                with recorded(ctx.note, request, session, action, target):
                    repository.create(data)
            else:
                number = item.id
                try:
                    with (
                        edits.guard(
                            ctx.database,
                            f"sappackages/{number}",
                            lambda: stored(number),
                            forms.shown(values),
                            form_titles(load(number), lists),
                            session,
                        ),
                        recorded(ctx.note, request, session, action, target),
                    ):
                        repository.update(number, data)
                except edits.EditConflictError as exc:
                    return form(request, session, load(number), exc.values, exc)
            return RedirectResponse(
                list_url(data.checklist, data.system, msg="saved"), status_code=303
            )

        return await run_in_threadpool(handle)

    @router.post("/new", response_class=HTMLResponse)
    async def create(request: Request, session: SessionDep) -> Response:
        return await save(request, session, None)

    @router.get("/{item_id}", response_class=HTMLResponse)
    def edit(request: Request, session: SessionDep, item_id: int) -> Response:
        require_write(request)
        item = load(item_id)
        return form(request, session, item, edits.marked(stored(item_id)))

    @router.post("/{item_id}", response_class=HTMLResponse)
    async def update(request: Request, session: SessionDep, item_id: int) -> Response:
        return await save(request, session, item_id)

    @router.post("/{item_id}/status")
    async def status(request: Request, session: SessionDep, item_id: int) -> Response:
        require_write(request)
        fields = await posted(request, session, "status", "dir")

        def handle() -> Response:
            item = load(item_id)
            title = STATUS_TITLES.get(fields["status"])
            if title is None:
                raise StarletteHTTPException(status_code=400)
            if fields["status"] != item.status:
                target = f"{_target(item, repository.lists())}: {title}"
                with recorded(ctx.note, request, session, "SAP-Package-Status ändern", target):
                    repository.set_status(item_id, fields["status"])
            url = list_url(
                item.checklist, item.system_key, descending=fields["dir"] == "desc", msg="saved"
            )
            return RedirectResponse(f"{url}#punkt-{item_id}", status_code=303)

        return await run_in_threadpool(handle)

    @router.post("/{item_id}/delete")
    async def delete(request: Request, session: SessionDep, item_id: int) -> Response:
        require_write(request)
        fields = await posted(request, session, "confirm")

        def handle() -> Response:
            item = load(item_id)
            if fields["confirm"] != "1":
                return RedirectResponse(f"{PREFIX}/{item_id}", status_code=303)
            with recorded(
                ctx.note,
                request,
                session,
                "SAP-Package-Punkt löschen",
                _target(item, repository.lists()),
            ):
                repository.delete(item_id)
            url = list_url(item.checklist, item.system_key, msg="deleted")
            return RedirectResponse(url, status_code=303)

        return await run_in_threadpool(handle)

    return router
