"""Berichte: die Management-Summary, als Seite und als PDF."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from ...db import utc_now
from ...ui.kit import SessionDep
from .. import pdf, summary
from ..kinds import KINDS, team_query
from ..kinds import SUMMARY as KIND_SUMMARY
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
        return summary.build(
            database, chosen(request), allowed_apps(request), ctx.chosen_team(request)
        )

    @router.get(SUMMARY, response_class=HTMLResponse)
    def management(request: Request, session: SessionDep) -> Response:
        found = chosen_summary(request)
        return page(
            request,
            session,
            "summary.html",
            SUMMARY,
            found.period,
            found.team,
            report=found,
            rules=[rule for rule in summary.RULES if rule[0] in {a.app for a in found.areas}],
            pdf_href=f"{PREFIX}{SUMMARY}.pdf?{found.period.query}{team_query(found.team)}",
        )

    @router.get(SUMMARY + ".pdf")
    def management_pdf(request: Request, session: SessionDep) -> Response:
        found = chosen_summary(request)
        now = utc_now().astimezone(settings.display_timezone)
        link = ""
        if settings.base_url:
            href = KINDS[KIND_SUMMARY].href(found.period, found.team)
            link = settings.base_url.rstrip("/") + href
        note = ctx.notes.get(KINDS[KIND_SUMMARY], found.period, found.team)
        body = pdf.render(
            found,
            portal_title=settings.title,
            link=link,
            created=now.strftime("%d.%m.%Y %H:%M"),
            note=note.printed(database, settings.display_timezone) if note else None,
        )
        name = f"management-summary-{found.period.key}.pdf"
        return Response(
            body,
            media_type="application/pdf",
            headers={"Content-Disposition": f'inline; filename="{name}"'},
        )

    return router
