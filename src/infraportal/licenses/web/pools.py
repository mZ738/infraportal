"""Lizenzen und Zugänge: Seiten der Lizenzpools (seit 3.43.0).

Ein Pool fasst Lizenzen zusammen, die sich einen gekauften Bestand teilen (``pool_view`` in
licenses/evaluate.py).
"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from ... import csvexport, edits, followups
from ...db import utc_now
from ...fielderrors import FormError
from ...repository import Session
from ...security import tokens_equal
from ...ui.kit import SessionDep, form_str, require_write
from .. import forms
from ..evaluate import PoolView
from ..history import NARROW, WIDE, usage_chart
from ..models import Pool
from .common import PREFIX
from .context import WebContext


def pool_gone(item: Pool) -> followups.Gone:
    return followups.Gone("licenses/pools", item.id, item.name, item.team)


async def _read(request: Request, session: Session) -> tuple[dict[str, str], list[str]]:
    """Formular eines Pools nach geprüftem CSRF-Token: Felder und angekreuzte Lizenzen."""
    async with request.form(max_files=0, max_fields=forms.MAX_MEMBERS + 10) as form:
        token = form.get("csrf_token")
        if not tokens_equal(token if isinstance(token, str) else "", session.csrf_token):
            raise StarletteHTTPException(status_code=403)
        values = {name: form_str(form.get(name)) for name in (*forms.POOL_FIELDS, edits.SEEN)}
        members = [value for value in form.getlist("member") if isinstance(value, str)]
    return values, members


def create_router(ctx: WebContext) -> APIRouter:
    prefix, repository = PREFIX, ctx.repository
    router = APIRouter()

    def day(moment: datetime) -> str:
        return moment.astimezone(ctx.zone).strftime("%d.%m.%Y")

    def load(pool_id: int) -> Pool:
        item = repository.pool(pool_id)
        if item is None:
            raise StarletteHTTPException(status_code=404)
        return item

    def form_page(
        request: Request,
        session: Session,
        item: Pool | None,
        values: dict[str, str],
        members: set[int],
        error: Exception | None = None,
    ) -> Response:
        result = ctx.current()
        view = next((p for p in result.pools if item and p.item.id == item.id), None)
        history = repository.pool_history(item.id) if item else []
        now = utc_now()
        return ctx.render(
            request,
            "pool_form.html",
            session,
            item=item,
            view=view,
            values=values,
            members=members,
            error=error,
            licenses=sorted(
                (lv.item for lv in result.licenses), key=lambda i: (i.label.casefold(), i.id)
            ),
            pool_names={p.item.id: p.item.name for p in result.pools},
            history=history,
            charts=[
                usage_chart(history, now, WIDE, 5, day),
                usage_chart(history, now, NARROW, 3, day),
            ],
            form_action=f"{prefix}/pools/{item.id}" if item else f"{prefix}/pools/new",
            status_code=getattr(error, "status_code", 400) if error else 200,
        )

    def stored_values(item: Pool) -> dict[str, str]:
        return {**forms.pool_values(item), "members": forms.members_value(item.member_ids)}

    def license_teams() -> dict[int, tuple[str, str]]:
        return {item.id: (item.product, item.team) for item in repository.licenses()}

    def rows() -> list[PoolView]:
        return sorted(ctx.current().pools, key=lambda v: (v.item.name.casefold(), v.item.id))

    @router.get("/pools", response_class=HTMLResponse)
    def pools(request: Request, session: SessionDep) -> Response:
        return ctx.render(request, "pools.html", session, rows=rows())

    @router.get("/pools.csv")
    def pools_csv(request: Request, session: SessionDep) -> Response:
        found = rows()
        ctx.note(request, session, "Lizenzpools exportieren", f"{len(found)} Zeilen", "ok")
        return csvexport.response("lizenzpools.csv", forms.POOL_CSV, forms.pool_rows(found))

    @router.get("/pools/new", response_class=HTMLResponse)
    def pool_new(request: Request, session: SessionDep) -> Response:
        require_write(request)
        return form_page(request, session, None, forms.pool_values(None), set())

    @router.post("/pools/new", response_class=HTMLResponse)
    async def pool_create(
        request: Request,
        session: SessionDep,
    ) -> Response:
        require_write(request)
        values, members = await _read(request, session)

        def handle() -> Response:
            teams = license_teams()
            try:
                data = forms.parse_pool(values, members, teams, teams)
            except FormError as exc:
                chosen = {int(m) for m in members if m.isascii() and m.isdigit() and len(m) < 10}
                return form_page(request, session, None, values, chosen, exc)
            number = repository.save_pool(data)
            ctx.note(request, session, "Lizenzpool anlegen", f"{data.name} (#{number})", "ok")
            return RedirectResponse(f"{prefix}/pools/{number}?msg=saved", status_code=303)

        return await run_in_threadpool(handle)

    @router.get("/pools/{pool_id}", response_class=HTMLResponse)
    def pool_page(
        request: Request,
        session: SessionDep,
        pool_id: int,
    ) -> Response:
        item = load(pool_id)
        values = edits.marked(stored_values(item))
        return form_page(request, session, item, values, set(item.member_ids))

    @router.post("/pools/{pool_id}", response_class=HTMLResponse)
    async def pool_update(
        request: Request,
        session: SessionDep,
        pool_id: int,
    ) -> Response:
        require_write(request)
        values, members = await _read(request, session)

        def handle() -> Response:
            item = load(pool_id)
            teams = license_teams()
            try:
                data = forms.parse_pool(values, members, teams, teams)
            except FormError as exc:
                chosen = {int(m) for m in members if m.isascii() and m.isdigit() and len(m) < 10}
                return form_page(request, session, item, values, chosen, exc)
            try:
                with edits.guard(
                    ctx.database,
                    f"licenses/pool/{pool_id}",
                    lambda: stored_values(load(pool_id)),
                    {**values, "members": forms.members_value(data.member_ids)},
                    forms.pool_titles(repository.licenses()),
                    session,
                ):
                    repository.save_pool(data, pool_id)
            except edits.EditConflictError as exc:
                chosen = {int(number) for number in exc.values["members"].split()}
                return form_page(request, session, load(pool_id), exc.values, chosen, exc)
            ctx.note(request, session, "Lizenzpool ändern", f"{data.name} (#{pool_id})", "ok")
            return RedirectResponse(f"{prefix}/pools/{pool_id}?msg=saved", status_code=303)

        return await run_in_threadpool(handle)

    @router.get("/pools/{pool_id}/delete", response_class=HTMLResponse)
    def pool_delete_page(
        request: Request,
        session: SessionDep,
        pool_id: int,
    ) -> Response:
        require_write(request)
        item = load(pool_id)
        return ctx.render(
            request,
            "confirm_delete.html",
            session,
            title=f"Lizenzpool „{item.name}“ löschen?",
            extra=" Die Lizenzen bleiben erhalten, ohne Pool; ihre Auslastung meldet dann wieder"
            " jede für sich.",
            action=f"{prefix}/pools/{pool_id}/delete",
            cancel=f"{prefix}/pools/{pool_id}",
            followup=followups.preview(ctx.followups, request, [pool_gone(item)]),
        )

    @router.post("/pools/{pool_id}/delete")
    async def pool_delete(
        request: Request,
        session: SessionDep,
        pool_id: int,
    ) -> Response:
        require_write(request)
        await _read(request, session)

        def handle() -> Response:
            item = load(pool_id)
            # Seit 3.71.0: der Eintrag in der Transaktion der Löschung.
            with ctx.recorded(request, session, "Lizenzpool löschen", f"{item.name} (#{pool_id})"):
                repository.delete_pool(pool_id)
            return RedirectResponse(
                f"{prefix}/pools?msg=deleted",
                status_code=303,
                background=followups.after_delete(ctx.followups, request, [pool_gone(item)]),
            )

        return await run_in_threadpool(handle)

    return router
