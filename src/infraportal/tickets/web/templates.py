"""Tickets: Formularvorlagen pflegen und im Formular „Ticket anlegen“ übernehmen.

Pflegen darf die Rolle „Benutzer“. Wer auf Teams eingeschränkt ist, sieht die Vorlagen der eigenen
Teams und die für alle, ändert aber nur die der eigenen (teamscope.SHARED_WHEN_EMPTY).
"""

from __future__ import annotations

from contextlib import nullcontext

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException

from ... import edits, teamscope
from ...audit import note as audit_note
from ...repository import Session
from ...security import tokens_equal
from ...team_term import TERM
from ...ui.kit import SessionDep, form_str, posted, recorded, require_write
from ..form import MAX_TENANTS, FormError
from ..formtemplates import (
    FIELDS,
    MAX_DUE_DAYS,
    MAX_NAME,
    FormTemplate,
    TemplateRefusedError,
    fill,
    read_template,
)
from ..images import FIELD as IMAGES_FIELD
from ..images import MAX_IMAGES, RESELECT
from ..tree import MAX_DEPTH
from .common import FETCH_HEADER, PREFIX, _int
from .context import TicketsContext, chosen_from
from .tree import index_page

HOME = f"{PREFIX}/templates"


def edit_titles() -> dict[str, str]:
    """Die Felder in der Meldung zu gleichzeitigem Bearbeiten (``edits.guard``)."""
    return {
        "name": "Name der Vorlage",
        "team": TERM.one,
        "title": "Titel des Tickets",
        "due_days": "Fällig in Tagen",
        "description": "Beschreibung",
        "tenants": "Mandant",
    }


def ticked(names: list[str]) -> str:
    """Die Haken bei „Mandant“ als ein Wert; ein Name enthält kein Komma."""
    return ", ".join(sorted(set(names)))


async def read_fields(
    request: Request, session: Session, names: tuple[str, ...], *, max_files: int = 0
) -> tuple[dict[str, str], list[str], bool]:
    """Felder und angehakte Mandanten eines Formulars nach geprüftem CSRF-Token, und ob
    Bilder dabei waren (gelesen werden sie nicht)."""
    async with request.form(max_files=max_files, max_fields=MAX_TENANTS + 40) as form:
        if not tokens_equal(form_str(form.get("csrf_token")), session.csrf_token):
            raise StarletteHTTPException(status_code=403)
        picked = [form_str(value) for value in form.getlist("tenants")]
        files = any(
            isinstance(item, UploadFile) and item.filename for item in form.getlist(IMAGES_FIELD)
        )
        return {name: form_str(form.get(name)) for name in names}, picked, files


def create_router(ctx: TicketsContext) -> APIRouter:
    router = APIRouter()
    templates = ctx.templates

    def load(template_id: int) -> FormTemplate:
        found = templates.get(template_id)
        if found is None:
            raise StarletteHTTPException(status_code=404)
        return found

    def load_own(template_id: int) -> FormTemplate:
        """Eine Vorlage, die diese Person ändern darf; die für alle ist für Eingeschränkte
        nur lesbar."""
        found = load(template_id)
        if not teamscope.allows(found.team):
            raise StarletteHTTPException(status_code=403)
        return found

    def tenant_names() -> list[str]:
        return ctx.tenants() if ctx.tenants is not None else []

    def note(request: Request, session: Session, action: str, target: str) -> None:
        audit_note(request, ctx.audit, session.user.username, action, target=target)

    def stored_values(template: FormTemplate) -> dict[str, str]:
        """Die gespeicherte Vorlage, wie das Formular sie zeigt: Ein Mandant, der nicht mehr in
        der Liste steht, hat dort keinen Haken."""
        listed = set(tenant_names())
        return {
            **{name: str(getattr(template, name)) for name in FIELDS},
            "due_days": "" if template.due_days is None else str(template.due_days),
            "tenants": ticked([name for name in template.tenants if name in listed]),
        }

    def page(
        request: Request,
        session: Session,
        *,
        template: FormTemplate | None = None,
        values: dict[str, str] | None = None,
        picked: list[str] | None = None,
        error: FormError | edits.EditConflictError | None = None,
        status_code: int = 200,
    ) -> Response:
        """Die Liste mit dem Formular zum Anlegen, oder mit ``template`` das Bearbeiten."""
        if values is None:
            values = dict.fromkeys(FIELDS, "")
            if template is not None:
                values = edits.marked(stored_values(template))
                picked = list(template.tenants)
        return ctx.render(
            request,
            "template_edit.html" if template else "templates.html",
            session,
            status_code=status_code,
            template=template,
            # Nur die Liste braucht alle Vorlagen.
            form_templates=[] if template else templates.all(),
            may_change=lambda found: teamscope.allows(found.team),
            scoped=teamscope.current() is not None,
            values=values,
            picked=picked or [],
            error=error,
            tenant_names=tenant_names(),
            team_names=ctx.teams() if ctx.teams is not None else [],
            max_name=MAX_NAME,
            max_due_days=MAX_DUE_DAYS,
        )

    def save(
        request: Request,
        session: Session,
        template: FormTemplate | None,
        values: dict[str, str],
        picked: list[str],
    ) -> Response:
        try:
            data = read_template(values, picked, tenant_names())
            action = "Formularvorlage ändern" if template else "Formularvorlage anlegen"
            target = f"{data.name} ({data.team or 'für alle'})"
            guarded = (
                edits.guard(
                    ctx.database,
                    f"tickets/template/{template.id}",
                    lambda: stored_values(load_own(template.id)),
                    {**values, "tenants": ticked(picked)},
                    edit_titles(),
                    session,
                )
                if template
                else nullcontext()
            )
            with guarded, recorded(note, request, session, action, target):
                try:
                    templates.save(
                        template.id if template else None, data, actor=session.user.username
                    )
                except TemplateRefusedError as exc:
                    raise FormError(str(exc), "name") from exc
        except FormError as exc:
            return page(
                request,
                session,
                template=template,
                values=values,
                picked=picked,
                error=exc,
                status_code=400,
            )
        except edits.EditConflictError as exc:
            return page(
                request,
                session,
                template=template,
                values=exc.values,
                picked=exc.values["tenants"].split(", "),
                error=exc,
                status_code=exc.status_code,
            )
        return RedirectResponse(f"{HOME}?msg=template_saved", status_code=303)

    @router.get("/templates", response_class=HTMLResponse)
    def overview(request: Request, session: SessionDep) -> Response:
        return page(request, session)

    @router.post("/templates", response_class=HTMLResponse)
    async def create(request: Request, session: SessionDep) -> Response:
        require_write(request)
        values, picked, _ = await read_fields(request, session, FIELDS)
        return await run_in_threadpool(save, request, session, None, values, picked)

    @router.get("/templates/{template_id}", response_class=HTMLResponse)
    def edit_form(request: Request, template_id: int, session: SessionDep) -> Response:
        require_write(request)
        return page(request, session, template=load_own(template_id))

    @router.post("/templates/{template_id}", response_class=HTMLResponse)
    async def edit(request: Request, template_id: int, session: SessionDep) -> Response:
        require_write(request)
        values, picked, _ = await read_fields(request, session, (*FIELDS, edits.SEEN))

        def handle() -> Response:
            return save(request, session, load_own(template_id), values, picked)

        return await run_in_threadpool(handle)

    @router.post("/templates/{template_id}/delete")
    async def delete(request: Request, template_id: int, session: SessionDep) -> Response:
        require_write(request)
        fields = await posted(request, session, "confirm")

        def handle() -> Response:
            template = load_own(template_id)
            if fields["confirm"] != "1":
                raise StarletteHTTPException(status_code=400)
            target = f"{template.name} ({template.team or 'für alle'})"
            with recorded(note, request, session, "Formularvorlage löschen", target):
                templates.delete(template.id)
            return RedirectResponse(f"{HOME}?msg=template_deleted", status_code=303)

        return await run_in_threadpool(handle)

    @router.post("/create/template", response_class=HTMLResponse)
    async def use(request: Request, session: SessionDep) -> Response:
        """Füllt die leeren Felder des Ticket-Formulars aus einer Vorlage. Angelegt wird nichts,
        und schon Eingetragenes bleibt."""
        require_write(request)
        names = ("title", "description", "assigned_to", "due", "task", "checklist", "after")
        levels = tuple(f"l{depth}" for depth in range(MAX_DEPTH + 1))
        # Ohne JavaScript kommt das ganze Formular samt Dateifeld an.
        values, picked, with_images = await read_fields(
            request, session, ("template", *names, *levels), max_files=4 * MAX_IMAGES
        )
        by_script = request.headers.get(FETCH_HEADER) == "1"

        def handle() -> Response:
            template = templates.get(_int(values["template"]) or 0)
            message = "Bitte zuerst eine Vorlage wählen."
            entered, tenants = values, picked
            if template is not None:
                filled = fill(
                    template,
                    values,
                    picked,
                    tenant_names=tenant_names(),
                    due_enabled=bool(ctx.due_field),
                    today=ctx.today(),
                )
                entered, tenants, message = filled.values, filled.picked, filled.message
            if by_script:
                fields = {name: entered[name] for name in ("title", "description", "due")}
                return JSONResponse({**fields, "tenants": tenants, "message": message})
            if with_images:
                message += RESELECT
            return index_page(
                ctx,
                request,
                session,
                chosen_from(values.get),
                entered=entered,
                picked=tenants,
                task_raw=values["task"],
                template_message=message,
            )

        return await run_in_threadpool(handle)

    return router
