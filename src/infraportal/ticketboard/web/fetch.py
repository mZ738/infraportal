"""Ticket-Übersicht: den Stand sofort aus Azure DevOps lesen."""

from __future__ import annotations

from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from ...ui.kit import SessionDep, posted, require_write
from ..view import TAB_TICKETS, Filter, read_tab
from .common import _FIELDS, PREFIX
from .context import BoardContext


def create_router(ctx: BoardContext) -> APIRouter:
    sync, log = ctx.sync, ctx.note
    router = APIRouter()

    @router.post("/abrufen")
    async def fetch(request: Request, session: SessionDep) -> Response:
        """Startet den Abruf im Hintergrund; das Ergebnis zeigt die Seite beim nächsten Laden.

        Bis 3.71.0 wartete die Anfrage auf den ganzen Abruf, bei vielen Tickets Minuten; ein
        Proxy brach dann ab, der Abruf lief weiter."""
        require_write(request)
        fields = await posted(request, session, *_FIELDS, max_fields=12)
        chosen = Filter.read(fields)
        if sync is None:
            raise StarletteHTTPException(status_code=409)
        started = sync.start_background()
        await run_in_threadpool(
            log,
            request,
            session,
            "Ticket-Übersicht abrufen",
            "gestartet" if started else "läuft schon",
        )
        query = {**chosen.query(), "msg": "started" if started else "busy"}
        if (tab := read_tab(fields.get("tab"))) != TAB_TICKETS:
            query["tab"] = tab
        return RedirectResponse(f"{PREFIX}/?{urlencode(query)}", status_code=303)

    return router
