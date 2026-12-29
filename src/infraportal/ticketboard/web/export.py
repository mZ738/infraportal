"""Ticket-Übersicht: die gefilterte Liste als CSV, auf Knopfdruck mit Personen."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from ... import csvexport
from ...ui.kit import SessionDep, posted
from ..lead_view import days_text, export_rows
from ..people import MAX_ALL, MAX_TICKETS, Person
from ..tickets import Rated
from ..view import Filter
from .common import _FIELDS, require_people
from .context import BoardContext


def create_router(ctx: BoardContext) -> APIRouter:
    zone, work_item_url, today = ctx.zone, ctx.work_item_url, ctx.today
    rated_tickets, with_people, log = ctx.rated_tickets, ctx.with_people, ctx.note
    router = APIRouter()

    def csv(rows: list[Rated], people: dict[int, Person] | None) -> Response:
        header = [
            "Nummer",
            "Titel",
            "Projekt",
            "Typ",
            "Zustand",
            "Priorität",
            "Erstellt",
            "Geändert",
            "Tage ohne Änderung",
            "Frist (Tage)",
            "Liegengeblieben",
            "Termin",
            "Termin überschritten (Tage)",
            "Zugewiesen",
            "Adresse",
        ]
        if people is not None:
            header += ["Person", "Konto", "Mailadresse"]

        def line(rated: Rated) -> list[object]:
            t = rated.ticket
            cells: list[object] = [
                t.id,
                t.title,
                t.project,
                t.type,
                t.state,
                t.priority,
                t.created.astimezone(zone).strftime("%d.%m.%Y %H:%M") if t.created else "",
                t.changed.astimezone(zone).strftime("%d.%m.%Y %H:%M"),
                rated.days_inactive,
                rated.threshold,
                "ja" if rated.stale else "nein",
                t.due.strftime("%d.%m.%Y") if t.due else "",
                rated.days_overdue or "",
                "ja" if t.assigned else "nein",
                work_item_url(t.project, t.id),
            ]
            if people is not None:
                person = people.get(t.id)
                cells += [person.name, person.account, person.mail] if person else ["", "", ""]
            return cells

        return csvexport.response(
            f"tickets-{today().isoformat()}.csv", header, [line(rated) for rated in rows]
        )

    @router.get("/export.csv")
    def export(request: Request, session: SessionDep) -> Response:
        """Die gefilterte Liste ohne Personen, alle Zeilen."""
        chosen = Filter.read(request.query_params)
        return csv([rated for rated in rated_tickets() if chosen.accepts(rated)], None)

    @router.get("/durchlaufzeit.csv")
    def export_lead_times(request: Request, session: SessionDep) -> Response:
        """Durchlaufzeit je Projekt und Monat, wie auf dem Reiter."""
        day = today()
        rows = export_rows(ctx.leads, Filter.read(request.query_params).project, day)
        header = [
            "Projekt",
            "Monat",
            "Abgeschlossen",
            "Median (Tage)",
            "85-%-Wert (Tage)",
            "Hinweis",
        ]
        return csvexport.response(
            f"durchlaufzeit-{day.isoformat()}.csv",
            header,
            [
                [
                    row.project,
                    row.month.strftime("%m.%Y"),
                    row.lead.count,
                    days_text(row.lead.median) if row.lead.count else "",
                    days_text(row.lead.most) if row.lead.count else "",
                    ", ".join(row.notes),
                ]
                for row in rows
            ],
        )

    @router.post("/export.csv")
    async def export_people(request: Request, session: SessionDep) -> Response:
        """Die gefilterte Liste mit Personen; dasselbe Recht und Protokoll wie auf der Seite."""
        require_people(request, session)
        fields = await posted(request, session, *_FIELDS, max_fields=12)
        everyone = fields["all"] == "1"
        require_people(request, session, everyone=everyone)
        chosen = Filter.read(fields)

        def handle() -> Response:
            base = [rated for rated in rated_tickets() if chosen.accepts(rated)]
            found, rows, note = with_people(
                chosen, base, limit=MAX_ALL if everyone else MAX_TICKETS
            )
            if note and not found:
                raise StarletteHTTPException(status_code=502, detail=note)
            log(
                request,
                session,
                "Personen zu Tickets exportieren",
                f"{len(base)} Tickets ({chosen.describe()})",
            )
            return csv(rows, found)

        return await run_in_threadpool(handle)

    return router
