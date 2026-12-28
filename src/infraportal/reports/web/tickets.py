"""Berichte: der Ticketbericht."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from ...config import TICKETBOARD_APP
from ...ticketboard.state_view import period_projects
from ...ui.kit import SessionDep
from .common import TICKETS
from .context import ReportsContext


def create_router(ctx: ReportsContext) -> APIRouter:
    router = APIRouter()
    page = ctx.page
    chosen = ctx.chosen
    require = ctx.require
    states = ctx.states

    @router.get(TICKETS, response_class=HTMLResponse)
    def tickets(request: Request, session: SessionDep) -> Response:
        require(request, TICKETBOARD_APP)
        period = chosen(request)
        projects, start_day, end_day = period_projects(states, period.first, period.last)
        return page(
            request,
            session,
            "tickets.html",
            TICKETS,
            period,
            projects=projects,
            start_day=start_day,
            end_day=end_day,
        )

    return router
