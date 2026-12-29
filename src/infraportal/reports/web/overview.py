"""Berichte: die Übersicht."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from ...ui.kit import SessionDep
from .. import overview
from .common import OVERVIEW
from .context import ReportsContext


def create_router(ctx: ReportsContext) -> APIRouter:
    router = APIRouter()
    database = ctx.database
    page = ctx.page
    chosen = ctx.chosen
    allowed_apps = ctx.allowed_apps
    chosen_team = ctx.chosen_team

    @router.get("/", response_class=HTMLResponse)
    def index(request: Request, session: SessionDep) -> Response:
        period = chosen(request)
        team = chosen_team(request)
        return page(
            request,
            session,
            "index.html",
            OVERVIEW,
            period,
            team,
            report=overview.build(database, period, allowed_apps(request), team),
            spark=(overview.SPARK_WIDTH, overview.SPARK_HEIGHT),
        )

    return router
