"""„Alle auf Offen setzen“: eine Checkliste für die nächste Bereitstellung zurücksetzen."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from ...security import tokens_equal
from ...ui.kit import SessionDep, form_str, recorded, require_write
from ..models import split_tenants
from .common import MAX_TENANT_CHOICES, known_list, known_system, list_url, system_title
from .context import WebContext


def create_router(ctx: WebContext) -> APIRouter:
    repository = ctx.repository
    router = APIRouter()

    def choices(checklist: str, system: str) -> list[str]:
        """Die Vorschlagsliste, dazu Mandanten, die nur an Punkten dieser Checkliste stehen."""
        used = [item.tenants for item in repository.items(checklist, system)]
        return split_tenants(",".join([*ctx.tenant_choices(), *used]))[:MAX_TENANT_CHOICES]

    @router.get("/reset", response_class=HTMLResponse)
    def page(request: Request, session: SessionDep) -> Response:
        require_write(request)
        checklist = known_list(request.query_params.get("list", ""), repository.lists())
        system = known_system(request.query_params.get("system", ""), ctx.system_choices())
        if not system or not checklist:
            return RedirectResponse(list_url(checklist), status_code=303)
        return ctx.render(
            request,
            "reset.html",
            session,
            checklist=checklist,
            system=system,
            count=len(repository.items(checklist, system)),
            choices=choices(checklist, system),
        )

    @router.post("/reset")
    async def run(request: Request, session: SessionDep) -> Response:
        require_write(request)
        async with request.form(max_files=0, max_fields=MAX_TENANT_CHOICES + 5) as form:
            if not tokens_equal(form_str(form.get("csrf_token")), session.csrf_token):
                raise StarletteHTTPException(status_code=403)
            checklist = form_str(form.get("list"))
            raw_system = form_str(form.get("system"))
            confirmed = form_str(form.get("confirm")) == "1"
            wanted = {form_str(value) for value in form.getlist("tenant")}

        def handle() -> Response:
            system = known_system(raw_system, ctx.system_choices())
            lists = repository.lists()
            if checklist not in lists or not system or not confirmed:
                raise StarletteHTTPException(status_code=400)
            # Was nicht (mehr) zur Wahl steht, ist ein Fehler und nicht „nichts gewählt“: Sonst
            # blieben die alten Mandanten unbemerkt stehen.
            tenants = [tenant for tenant in choices(checklist, system) if tenant in wanted]
            if len(tenants) != len(wanted):
                raise StarletteHTTPException(status_code=400)
            target = f"{lists[checklist]}, {system_title(system)}"
            if tenants:
                target += f"; Mandanten: {', '.join(tenants)}"
            with recorded(
                ctx.note, request, session, "SAP Packages: alle auf Offen setzen", target[:500]
            ):
                repository.reset(checklist, system, tenants)
            return RedirectResponse(list_url(checklist, system, msg="reset"), status_code=303)

        return await run_in_threadpool(handle)

    return router
