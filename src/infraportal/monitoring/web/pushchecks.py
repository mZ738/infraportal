"""Monitoring: Seite „Push-Prüfungen“ (seit 3.42.0). Lesen alle mit Zugang, Löschen und das
Sachgebiet setzen (seit 3.45.0) braucht die Rolle „Benutzer“ in der Anwendung. Angelegt werden
Prüfungen nur per API (pushchecks.py)."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from ... import edits
from ...db import utc_now
from ...fielderrors import FormError
from ...repository import Session
from ...team_term import TERM
from ...teams import check_team
from ...ui.kit import SessionDep, posted, recorded, require_write
from ..pushchecks import STATE_STALE, STATE_TITLES, STATUS_OK, PushCheck, PushCheckRepository
from .common import PREFIX
from .context import MonitoringContext

# Derselbe Logger wie für ``note`` in app.py, damit die Zeile gleich bleibt.
logger = logging.getLogger("infraportal.monitoring.web")

STATE_ORDER = {"critical": 0, STATE_STALE: 1, "warning": 2, STATUS_OK: 3}


def create_router(ctx: MonitoringContext) -> APIRouter:
    router = APIRouter()
    settings, render, note, prefix = ctx.settings, ctx.render, ctx.note, PREFIX
    repository = PushCheckRepository(ctx.database)
    default_minutes = settings.monitoring.push_interval_minutes

    @router.get("/push", response_class=HTMLResponse)
    def push_page(request: Request, session: SessionDep) -> Response:
        now = utc_now()
        rows = [(check, check.state(now, default_minutes)) for check in repository.all()]
        # Was nicht in Ordnung ist, zuerst.
        rows.sort(key=lambda row: (STATE_ORDER.get(row[1], 9), row[0].name.casefold()))
        counts = {state: sum(1 for _, s in rows if s == state) for state in STATE_TITLES}
        return render(
            request,
            "push.html",
            session,
            rows=rows,
            counts=counts,
            state_titles=STATE_TITLES,
            default_minutes=default_minutes,
            now=now,
        )

    def check_page(
        request: Request,
        session: Session,
        check: PushCheck,
        *,
        values: dict[str, str] | None = None,
        error: FormError | None = None,
    ) -> Response:
        return render(
            request,
            "push_check.html",
            session,
            status_code=getattr(error, "status_code", 400) if error else 200,
            check=check,
            state=check.state(utc_now(), default_minutes),
            state_titles=STATE_TITLES,
            default_minutes=default_minutes,
            values=values or edits.marked({"team": check.team}),
            error=error,
        )

    def load(check_id: int) -> PushCheck:
        check = repository.get(check_id)
        if check is None:
            raise StarletteHTTPException(status_code=404)
        return check

    @router.get("/push/{check_id}", response_class=HTMLResponse)
    def push_check(request: Request, check_id: int, session: SessionDep) -> Response:
        return check_page(request, session, load(check_id))

    @router.post("/push/{check_id}/team", response_class=HTMLResponse)
    async def push_team(request: Request, check_id: int, session: SessionDep) -> Response:
        """Sachgebiet der Prüfung (seit 3.45.0, Pflicht). Meldet das Skript ein anderes per
        ``team``, gilt mit der nächsten Meldung wieder das."""
        require_write(request)
        fields = await posted(request, session, "team", edits.SEEN)

        def handle() -> Response:
            check = load(check_id)
            try:
                team = check_team(fields["team"])
            except ValueError as exc:
                error = FormError.one("team", str(exc))
                return check_page(request, session, check, values=fields, error=error)
            try:
                with edits.guard(
                    ctx.database,
                    f"monitoring/push/{check_id}",
                    lambda: {"team": load(check_id).team},
                    fields,
                    {"team": TERM.one},
                    session,
                ):
                    repository.set_team(check.id, team)
            except edits.EditConflictError as exc:
                return check_page(request, session, load(check_id), values=exc.values, error=exc)
            note(request, session, f"Gemeldete Prüfung: {TERM.one} setzen", f"{check.name}: {team}")
            return RedirectResponse(f"{prefix}/push/{check.id}?msg=team_saved", status_code=303)

        return await run_in_threadpool(handle)

    @router.post("/push/{check_id}/delete")
    async def push_delete(request: Request, check_id: int, session: SessionDep) -> Response:
        require_write(request)
        await posted(request, session)

        def handle() -> Response:
            check = load(check_id)
            action = "Gemeldete Prüfung löschen"
            # Seit 3.71.0: der Eintrag in der Transaktion der Löschung.
            with recorded(note, request, session, action, check.name) as entry:
                repository.delete(check_id)
            if entry.written:
                # Die Zeile, die sonst note schreibt.
                logger.info("%s: %s von %s", action, check.name, session.user.username)
            return RedirectResponse(f"{prefix}/push?msg=push_deleted", status_code=303)

        return await run_in_threadpool(handle)

    return router
