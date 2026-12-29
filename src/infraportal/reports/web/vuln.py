"""Berichte: der Schwachstellenbericht."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from ...config import VULNERABILITIES_APP
from ...ui.kit import SessionDep
from .. import overview, vuln
from .common import VULN
from .context import ReportsContext


def create_router(ctx: ReportsContext) -> APIRouter:
    router = APIRouter()
    database = ctx.database
    page = ctx.page
    chosen = ctx.chosen
    require = ctx.require
    chosen_team = ctx.chosen_team

    @router.get(VULN, response_class=HTMLResponse)
    def vulnerabilities(request: Request, session: SessionDep) -> Response:
        require(request, VULNERABILITIES_APP)
        period = chosen(request)
        team = chosen_team(request)
        return page(
            request,
            session,
            "vuln.html",
            VULN,
            period,
            team,
            report=vuln.build(database, period, team),
            spark=(overview.SPARK_WIDTH, overview.SPARK_HEIGHT),
        )

    return router
