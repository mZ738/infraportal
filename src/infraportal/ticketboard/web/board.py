"""Ticket-Übersicht: die Seite mit ihren Reitern und die Personen auf Knopfdruck."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response
from starlette.concurrency import run_in_threadpool

from ...ui.kit import SessionDep, posted
from ..people import MAX_ALL, MAX_TICKETS
from ..view import TAB_PEOPLE, Filter, read_tab
from .common import _FIELDS, require_people
from .context import BoardContext


def create_router(ctx: BoardContext) -> APIRouter:
    render, rated_tickets, with_people, log = (
        ctx.render,
        ctx.rated_tickets,
        ctx.with_people,
        ctx.note,
    )
    router = APIRouter()

    @router.get("/", response_class=HTMLResponse)
    def index(request: Request, session: SessionDep) -> Response:
        params = request.query_params
        return render(request, session, Filter.read(params), read_tab(params.get("tab")))

    @router.post("/personen", response_class=HTMLResponse)
    async def show_people(request: Request, session: SessionDep) -> Response:
        """Dieselbe Seite mit Name, Konto und Mailadresse, live gelesen und nicht gespeichert.

        ``all=1`` (seit 4.4.0) liest die Personen aller Tickets der Übersicht, unabhängig von
        Projekt, Ansicht, Priorität und Suche; die Personenfilter gelten weiter."""
        require_people(request, session)
        fields = await posted(request, session, *_FIELDS, max_fields=12)
        everyone = fields["all"] == "1"
        require_people(request, session, everyone=everyone)
        chosen = Filter.read(fields)
        if everyone:
            chosen = Filter(person=chosen.person, no_mail=chosen.no_mail)

        def handle() -> Response:
            # Einmal bewerten, für den Filter und für die Seite.
            everything = rated_tickets()
            base = [rated for rated in everything if chosen.accepts(rated)]
            found, rows, note = with_people(
                chosen, base, limit=MAX_ALL if everyone else MAX_TICKETS
            )
            log(
                request,
                session,
                "Alle Personen zu Tickets abrufen" if everyone else "Personen zu Tickets abrufen",
                f"{len(base)} Tickets ({chosen.describe()})",
            )
            return render(
                request,
                session,
                chosen,
                TAB_PEOPLE,
                people=found,
                rows=rows,
                note=note,
                everything=everything,
                everyone=everyone,
            )

        return await run_in_threadpool(handle)

    return router
