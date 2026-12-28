"""Berichte: die Management-Summary, als Seite und als PDF."""

from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from ...config import MONITORING_APP
from ...db import utc_now
from ...teams import team_param
from ...ui.kit import SessionDep
from .. import pdf, summary
from .common import PREFIX, SUMMARY
from .context import ReportsContext


def create_router(ctx: ReportsContext) -> APIRouter:
    router = APIRouter()
    settings = ctx.settings
    database = ctx.database
    page = ctx.page
    chosen = ctx.chosen
    allowed_apps = ctx.allowed_apps

    def chosen_summary(request: Request) -> summary.Summary:
        team = team_param(request.query_params)[:200]
        if team and team not in summary.team_choices(database):
            team = ""
        return summary.build(database, chosen(request), allowed_apps(request), team)

    @router.get(SUMMARY, response_class=HTMLResponse)
    def management(request: Request, session: SessionDep) -> Response:
        found = chosen_summary(request)
        team_query = f"&team={quote(found.team)}" if found.team else ""
        return page(
            request,
            session,
            "summary.html",
            SUMMARY,
            found.period,
            report=found,
            teams=summary.team_choices(database),
            rules=[rule for rule in summary.RULES if rule[0] in {a.app for a in found.areas}],
            pdf_href=f"{PREFIX}{SUMMARY}.pdf?{found.period.query}{team_query}",
            abo=settings.is_enabled(MONITORING_APP),
            report_extra=team_query,
        )

    @router.get(SUMMARY + ".pdf")
    def management_pdf(request: Request, session: SessionDep) -> Response:
        found = chosen_summary(request)
        now = utc_now().astimezone(settings.display_timezone)
        team_query = f"&team={quote(found.team)}" if found.team else ""
        link = ""
        if settings.base_url:
            link = (
                f"{settings.base_url.rstrip('/')}{PREFIX}{SUMMARY}?{found.period.query}{team_query}"
            )
        body = pdf.render(
            found, portal_title=settings.title, link=link, created=now.strftime("%d.%m.%Y %H:%M")
        )
        name = f"management-summary-{found.period.key}.pdf"
        return Response(
            body,
            media_type="application/pdf",
            headers={"Content-Disposition": f'inline; filename="{name}"'},
        )

    return router
