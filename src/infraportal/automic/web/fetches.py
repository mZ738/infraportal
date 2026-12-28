"""Automic: Abrufe ansehen, starten und die Verbindung prüfen."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from ...ui.kit import SessionDep, posted, require_write
from .common import PREFIX
from .context import AutomicContext


def create_router(ctx: AutomicContext) -> APIRouter:
    repository, config, sync, render = ctx.repository, ctx.config, ctx.sync, ctx.render
    note = ctx.note
    router = APIRouter()

    @router.get("/fetches", response_class=HTMLResponse)
    def fetches(request: Request, session: SessionDep) -> Response:
        return render(
            request,
            "fetches.html",
            session,
            fetches=repository.fetches(),
            running=sync.running,
            interval=config.interval_minutes,
            stored=repository.count(),
            check=None,
        )

    @router.post("/fetches/start")
    async def fetch_start(request: Request, session: SessionDep) -> Response:
        require_write(request)
        await posted(request, session)
        if not config.enabled:
            return RedirectResponse(f"{PREFIX}/fetches?msg=off", status_code=303)
        started = sync.start_background()
        await run_in_threadpool(
            note,
            request,
            session,
            "Läufe aus Automic abrufen",
            "Automic",
            "gestartet" if started else "läuft schon",
        )
        return RedirectResponse(
            f"{PREFIX}/fetches?msg={'fetch_started' if started else 'fetch_busy'}",
            status_code=303,
        )

    @router.post("/fetches/check", response_class=HTMLResponse)
    async def fetch_check(request: Request, session: SessionDep) -> Response:
        require_write(request)
        await posted(request, session)

        def handle() -> Response:
            ok, message = sync.check()
            note(
                request,
                session,
                "Verbindung zu Automic prüfen",
                "Automic",
                "ok" if ok else "fehlgeschlagen",
            )
            return render(
                request,
                "fetches.html",
                session,
                fetches=repository.fetches(),
                running=sync.running,
                interval=config.interval_minutes,
                stored=repository.count(),
                check=(ok, message),
            )

        return await run_in_threadpool(handle)

    return router
