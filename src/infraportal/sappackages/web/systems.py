"""Systeme: zu welcher Checkliste ein SAP-System gehört (seit 4.5.0)."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from ...security import tokens_equal
from ...ui.kit import SessionDep, form_str, recorded, require_write
from .common import PREFIX
from .context import WebContext

MAX_SYSTEMS = 500
"""So viele Systeme nimmt das Formular höchstens an."""


def create_router(ctx: WebContext) -> APIRouter:
    repository = ctx.repository
    router = APIRouter()

    @router.get("/systems", response_class=HTMLResponse)
    def page(request: Request, session: SessionDep) -> Response:
        assigned = repository.assignments()
        counts = repository.counts()
        rows = [
            (name, assigned.get(name.casefold(), ""), counts.get(name.casefold(), {}))
            for name in ctx.system_choices()[:MAX_SYSTEMS]
        ]
        return ctx.render(request, "systems.html", session, rows=rows)

    @router.post("/systems")
    async def save(request: Request, session: SessionDep) -> Response:
        require_write(request)
        async with request.form(max_files=0, max_fields=2 * MAX_SYSTEMS + 3) as form:
            if not tokens_equal(form_str(form.get("csrf_token")), session.csrf_token):
                raise StarletteHTTPException(status_code=403)
            names = [form_str(value) for value in form.getlist("name")]
            chosen = [form_str(value) for value in form.getlist("list")]

        def handle() -> Response:
            # Je Zeile Name und Checkliste in derselben Reihenfolge. Ein Name, den es nicht
            # (mehr) gibt, ist ein Fehler: Sonst entstünde eine Zuweisung für ein fremdes System.
            known = {name.casefold(): name for name in ctx.system_choices()}
            lists = repository.lists()
            if len(names) != len(chosen) or not set(chosen) <= {"", *lists}:
                raise StarletteHTTPException(status_code=400)
            if any(name.casefold() not in known for name in names):
                raise StarletteHTTPException(status_code=400)
            before = repository.assignments()
            changes = {
                known[name.casefold()]: checklist
                for name, checklist in zip(names, chosen, strict=True)
                if before.get(name.casefold(), "") != checklist
            }
            if changes:
                target = "; ".join(
                    f"{name}: {lists[checklist] if checklist else 'alle'}"
                    for name, checklist in changes.items()
                )
                audited = target if len(target) <= 500 else target[:499] + "…"
                with recorded(ctx.note, request, session, "SAP-Package-Systeme zuordnen", audited):
                    repository.assign(changes)
            return RedirectResponse(f"{PREFIX}/systems?msg=saved", status_code=303)

        return await run_in_threadpool(handle)

    return router
