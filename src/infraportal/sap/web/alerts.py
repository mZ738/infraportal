"""SAP: offene Meldungen aller Systeme."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from ...ui.kit import SessionDep
from ..models import LEVEL_BAD, LEVEL_WARN
from .context import SapContext


def create_router(ctx: SapContext) -> APIRouter:
    router = APIRouter()
    repository, render = ctx.repository, ctx.render

    @router.get("/alerts", response_class=HTMLResponse)
    def alerts(request: Request, session: SessionDep, level: str = "", sid: str = "") -> Response:
        found = repository.alerts()
        sids = sorted({alert.sid for alert in found})
        if level in (LEVEL_BAD, LEVEL_WARN):
            found = [alert for alert in found if alert.level == level]
        if sid in sids:
            found = [alert for alert in found if alert.sid == sid]
        return render(
            request, "alerts.html", session, alerts=found, sids=sids, level=level, sid=sid
        )

    return router
