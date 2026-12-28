"""Schwachstellen: Abrufe, Abruf starten, Verbindung prüfen."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from ... import teamscope
from ...repository import Session
from ...ui.kit import SessionDep, posted, require_write
from .common import (
    PREFIX,
)
from .context import VulnerabilitiesContext

CHECK_OK = "Verbindung in Ordnung."
"""„Verbindung prüfen“ für Eingeschränkte: ohne die Zahl der offenen Funde aller Sachgebiete."""


def create_router(ctx: VulnerabilitiesContext) -> APIRouter:
    router = APIRouter()
    config = ctx.config
    repository = ctx.repository
    render = ctx.render
    sync = ctx.sync
    note = ctx.note

    def page(request: Request, session: Session, check: tuple[bool, str] | None) -> Response:
        # Die Zahlen eines Abrufs zählen über alle Sachgebiete (keine
        # übergreifenden Zahlen für Eingeschränkte). Auch die Probeabfrage nennt eine solche.
        hidden = teamscope.overall_hidden()
        if hidden and check is not None and check[0]:
            check = (True, CHECK_OK)
        return render(
            request,
            "runs.html",
            session,
            runs=repository.runs(),
            running=sync.running,
            fetch_times=", ".join(at.strftime("%H:%M") for at in config.fetch_times),
            next_run=sync.next_run(),
            check=check,
            totals_note=teamscope.totals_note() if hidden else "",
        )

    @router.get("/runs", response_class=HTMLResponse)
    def runs(request: Request, session: SessionDep) -> Response:
        return page(request, session, None)

    @router.post("/runs/start")
    async def run_start(request: Request, session: SessionDep) -> Response:
        require_write(request)
        await posted(request, session)
        if not config.enabled:
            return RedirectResponse(f"{PREFIX}/runs?msg=run_off", status_code=303)
        started = sync.start_background()
        await run_in_threadpool(
            note,
            request,
            session,
            "Schwachstellen abrufen",
            "Security Center",
            "gestartet" if started else "läuft schon",
        )
        return RedirectResponse(
            f"{PREFIX}/runs?msg={'run_started' if started else 'run_busy'}", status_code=303
        )

    @router.post("/runs/check", response_class=HTMLResponse)
    async def run_check(request: Request, session: SessionDep) -> Response:
        require_write(request)
        await posted(request, session)
        ok, message = await run_in_threadpool(sync.check)
        await run_in_threadpool(
            note,
            request,
            session,
            "Verbindung zum Security Center prüfen",
            "Security Center",
            "ok" if ok else "fehlgeschlagen",
        )

        return await run_in_threadpool(page, request, session, (ok, message))

    return router
