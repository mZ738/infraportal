"""Lizenzen und Zugänge: Liste, Formular und Löschen der Lizenzen (seit 3.41.0)."""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from ... import csvexport, edits
from ...db import utc_now
from ...fielderrors import FormError
from ...followups import Gone
from ...followups import after_delete as followup_after
from ...followups import preview as followup_preview
from ...repository import Session
from ...ui.kit import SessionDep, posted, require_write
from .. import forms, lists
from ..evaluate import LEVEL_TITLES, report_state
from ..history import NARROW, WIDE, usage_chart
from ..models import License, current_figures
from .common import PREFIX
from .context import WebContext


def license_gone(item: License) -> Gone:
    return Gone("licenses/licenses", item.id, item.label, item.team)


def create_router(ctx: WebContext) -> APIRouter:
    repository, config, zone = ctx.repository, ctx.config, ctx.zone
    router = APIRouter()

    @router.get("/licenses", response_class=HTMLResponse)
    def licenses(
        request: Request, session: SessionDep, level: str = "", q: str = "", team: str = ""
    ) -> Response:
        query = q.strip()[:200]
        chosen = ctx.team_filter(team)
        return ctx.render(
            request,
            "licenses.html",
            session,
            rows=lists.license_rows(ctx.current().licenses, level, query, chosen),
            filters={"level": level if level in LEVEL_TITLES else "", "q": query, "team": chosen},
            pool_names=pool_names(),
            team_options=ctx.team_options(),
            figures=repository.latest_figures(),
        )

    def pool_names() -> dict[int, str]:
        return {pool.id: pool.name for pool in repository.pools()}

    def pool_teams() -> dict[int, tuple[str, str]]:
        return {pool.id: (pool.name, pool.team) for pool in repository.pools()}

    @router.get("/licenses.csv")
    def licenses_csv(
        request: Request, session: SessionDep, level: str = "", q: str = "", team: str = ""
    ) -> Response:
        rows = lists.license_rows(
            ctx.current().licenses, level, q.strip()[:200], ctx.team_filter(team)
        )
        ctx.note(request, session, "Lizenzen exportieren", f"{len(rows)} Zeilen", "ok")
        return csvexport.response(
            "lizenzen.csv",
            forms.LICENSE_CSV,
            forms.license_rows(rows, pool_names()),
        )

    def license_form(
        request: Request,
        session: Session,
        item: License | None,
        values: dict[str, str],
        error: Exception | None = None,
    ) -> Response:
        history = repository.usage_history(item.id) if item else []
        figure_points = repository.figure_history(item.id) if item else []
        now = utc_now()
        report = report_state(item, config, now) if item else ""
        pool = ctx.current().pool_of(item.id) if item and item.pool_id else None

        def day(moment: datetime) -> str:
            return moment.astimezone(zone).strftime("%d.%m.%Y")

        return ctx.render(
            request,
            "license_form.html",
            session,
            item=item,
            values=values,
            error=error,
            history=history,
            figures=current_figures(figure_points),
            figure_points=figure_points[:200],
            report=report,
            pool=pool,
            pools=repository.pools(),
            stale_minutes=config.report_stale_minutes,
            charts=[
                usage_chart(history, now, WIDE, 5, day),
                usage_chart(history, now, NARROW, 3, day),
            ],
            choices=ctx.system_choices(),
            form_action=f"{PREFIX}/licenses/{item.id}" if item else f"{PREFIX}/licenses/new",
            status_code=getattr(error, "status_code", 400) if error else 200,
        )

    @router.get("/licenses/new", response_class=HTMLResponse)
    def license_new(request: Request, session: SessionDep) -> Response:
        require_write(request)
        return license_form(request, session, None, forms.license_values(None))

    @router.post("/licenses/new", response_class=HTMLResponse)
    async def license_create(request: Request, session: SessionDep) -> Response:
        require_write(request)
        values = await posted(request, session, *forms.LICENSE_FIELDS, max_fields=24)

        def handle() -> Response:
            pools = pool_teams()
            try:
                data = forms.parse_license(values, ctx.defaults, ctx.resolve_systems, pools, pools)
            except FormError as exc:
                return license_form(request, session, None, values, exc)
            number = repository.save_license(data)
            ctx.note(request, session, "Lizenz anlegen", f"{data.product} (#{number})", "ok")
            return RedirectResponse(f"{PREFIX}/licenses?msg=saved", status_code=303)

        return await run_in_threadpool(handle)

    def load_license(license_id: int) -> License:
        item = repository.license(license_id)
        if item is None:
            raise StarletteHTTPException(status_code=404)
        return item

    @router.get("/licenses/{license_id}", response_class=HTMLResponse)
    def license_page(request: Request, session: SessionDep, license_id: int) -> Response:
        item = load_license(license_id)
        return license_form(request, session, item, edits.marked(forms.license_values(item)))

    @router.post("/licenses/{license_id}", response_class=HTMLResponse)
    async def license_update(request: Request, session: SessionDep, license_id: int) -> Response:
        require_write(request)
        values = await posted(request, session, *forms.LICENSE_FIELDS, edits.SEEN, max_fields=24)

        def handle() -> Response:
            item = load_license(license_id)
            pools = pool_teams()
            try:
                data = forms.parse_license(values, ctx.defaults, ctx.resolve_systems, pools, pools)
            except FormError as exc:
                return license_form(request, session, item, values, exc)
            # Was ein Skript meldet, ist im Formular gesperrt und ändert sich laufend.
            titles = {
                name: title
                for name, title in forms.license_titles(repository.pools()).items()
                if not item.locked(name)
            }
            try:
                with edits.guard(
                    ctx.database,
                    f"licenses/{license_id}",
                    lambda: forms.license_values(load_license(license_id)),
                    values,
                    titles,
                    session,
                ):
                    repository.save_license(data, license_id)
            except edits.EditConflictError as exc:
                return license_form(request, session, item, exc.values, exc)
            ctx.note(request, session, "Lizenz ändern", f"{data.product} (#{license_id})", "ok")
            return RedirectResponse(f"{PREFIX}/licenses?msg=saved", status_code=303)

        return await run_in_threadpool(handle)

    @router.get("/licenses/{license_id}/delete", response_class=HTMLResponse)
    def license_delete_page(request: Request, session: SessionDep, license_id: int) -> Response:
        require_write(request)
        item = load_license(license_id)
        return ctx.render(
            request,
            "confirm_delete.html",
            session,
            title=f"Lizenz „{item.label}“ löschen?",
            extra=(
                " Ein Skript meldet ihre Zahlen per API; meldet es sie weiter, legt die nächste"
                " Meldung sie neu an (ohne Zuständige, Ablauf und Server)."
                if item.reported
                else ""
            ),
            action=f"{PREFIX}/licenses/{license_id}/delete",
            cancel=f"{PREFIX}/licenses/{license_id}",
            followup=followup_preview(ctx.followups, request, [license_gone(item)]),
        )

    @router.post("/licenses/{license_id}/delete")
    async def license_delete(request: Request, session: SessionDep, license_id: int) -> Response:
        require_write(request)
        await posted(request, session)

        def handle() -> Response:
            item = load_license(license_id)
            # Seit 3.71.0: der Eintrag in der Transaktion der Löschung.
            with ctx.recorded(
                request, session, "Lizenz löschen", f"{item.product} (#{license_id})"
            ):
                repository.delete_license(license_id)
            return RedirectResponse(
                f"{PREFIX}/licenses?msg=deleted",
                status_code=303,
                background=followup_after(ctx.followups, request, [license_gone(item)]),
            )

        return await run_in_threadpool(handle)

    return router
