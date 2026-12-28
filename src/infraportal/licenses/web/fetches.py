"""Lizenzen und Zugänge: Seite der Abrufe aus AD und Azure DevOps (seit 3.41.0)."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool

from ...ui.kit import SessionDep, posted, require_write
from .common import PREFIX
from .context import WebContext


def create_router(ctx: WebContext) -> APIRouter:
    prefix, repository, sync, config = PREFIX, ctx.repository, ctx.sync, ctx.config
    render, note = ctx.render, ctx.note
    router = APIRouter()

    @router.get("/fetches", response_class=HTMLResponse)
    def fetches(request: Request, session: SessionDep) -> Response:
        return render(
            request,
            "fetches.html",
            session,
            fetches=repository.fetches(),
            running=sync.running,
            hours=config.fetch_hours,
            ad_selected=config.ad_selected,
            ad_ready=sync.ad_ready,
            azdo_ready=sync.azure_devops is not None,
            connections=[label for label, _ in sync.ad_connections],
            lockout_minutes=config.lockout_minutes,
            lock_checked=sync.lock_checked_at,
            lock_message=sync.lock_message,
        )

    @router.post("/fetches/start")
    async def fetch_start(request: Request, session: SessionDep) -> Response:
        require_write(request)
        await posted(request, session)
        if not sync.configured:
            return RedirectResponse(f"{prefix}/fetches?msg=off", status_code=303)
        started = sync.start_background()
        await run_in_threadpool(
            note,
            request,
            session,
            "Lizenzen und Zugänge abrufen",
            "AD und Azure DevOps",
            "gestartet" if started else "läuft schon",
        )
        return RedirectResponse(
            f"{prefix}/fetches?msg={'fetch_started' if started else 'fetch_busy'}",
            status_code=303,
        )

    return router
