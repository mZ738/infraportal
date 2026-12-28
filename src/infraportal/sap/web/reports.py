"""SAP: eingegangene Berichte der Skripte."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from ... import teamscope
from ...ui.kit import SessionDep
from .context import SapContext


def create_router(ctx: SapContext) -> APIRouter:
    router = APIRouter()
    repository, render = ctx.repository, ctx.render

    @router.get("/reports", response_class=HTMLResponse)
    def reports(request: Request, session: SessionDep) -> Response:
        return render(
            request,
            "reports.html",
            session,
            reports=repository.reports(),
            # Ein Bericht zählt die Datenbanken aller Sachgebiete (keine
            # übergreifenden Zahlen für Eingeschränkte).
            totals_note=teamscope.totals_note() if teamscope.overall_hidden() else "",
        )

    return router
