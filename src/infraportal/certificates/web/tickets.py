"""Tickets in Azure DevOps: Vorschau der fälligen Zertifikate und Anlage per Knopf."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from ...db import utc_now
from ...devopstickets import TicketNotCreated, personal_client, request_log
from ...ui.kit import SessionDep
from ..tickets import TicketOutcome, TicketRun, TicketService
from .common import ViewerDep
from .context import WebContext

logger = logging.getLogger(__name__)


def create_router(ctx: WebContext) -> APIRouter:
    router = APIRouter()
    read_form = ctx.read_form
    render = ctx.render

    def service() -> TicketService:
        if ctx.tickets is None:
            raise StarletteHTTPException(status_code=404)
        return ctx.tickets

    def page(
        request: Request, session, run: TicketRun | None = None, *, refused: bool = False
    ) -> Response:
        tickets = service()
        return render(
            request,
            "tickets.html",
            session,
            status_code=403 if refused else 200,
            pat_refused=refused,
            config=tickets.settings,
            devops=tickets.devops,
            due=tickets.find_due(),
            run=run,
        )

    @router.get("/tickets", response_class=HTMLResponse)
    def tickets_overview(request: Request, session: ViewerDep) -> Response:
        return page(request, session)

    @router.post("/tickets/run", response_class=HTMLResponse)
    async def tickets_run(request: Request, session: SessionDep) -> Response:
        tickets = service()
        async with read_form(request, session.csrf_token):
            pass

        def handle() -> Response:
            # Der gemeinsame Ablauf (``devopstickets``): Zugang der Person, senden, je Ticket
            # ein Eintrag im Änderungsprotokoll mit Nummer oder Grund.
            try:
                client = personal_client(lambda: ctx.ticket_client(session.user.id))
            except TicketNotCreated as exc:
                if exc.token_missing:
                    # Kein Ticket ohne eigenes Zugriffstoken; Azure DevOps wurde nicht gefragt.
                    return page(request, session, refused=True)
                # Das eigene Zugriffstoken ist nicht lesbar.
                run = TicketRun(
                    dry_run=False, failed=[TicketOutcome(0, "", utc_now(), error=str(exc))]
                )
            else:
                run = tickets.run_once(
                    client=client,
                    log=request_log(
                        request, ctx.audit, session.user.username, "Zertifikats-Ticket anlegen"
                    ),
                )
            logger.info(
                "Ticket-Lauf durch %s: %d angelegt, %d fehlgeschlagen",
                session.user.username,
                len(run.created),
                len(run.failed),
            )
            ctx.note(
                request,
                session,
                "Ticket-Lauf starten",
                f"{len(run.created)} angelegt, {len(run.failed)} fehlgeschlagen",
            )
            return page(request, session, run)

        return await run_in_threadpool(handle)

    return router
