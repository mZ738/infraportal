"""Alte Adressen der Berichte: Bis 3.29 standen sie unter /report, seit 3.30.0 in der Anwendung
Berichte unter /reports/. Lesezeichen und weitergegebene Adressen führen dorthin, mit Zeitraum.
Wie jede Seite des Portals erst nach der Anmeldung."""

from __future__ import annotations

from collections.abc import Callable

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse, Response

from ..config import REPORTS_APP
from .context import PortalContext

MOVED = {
    "/report": f"/{REPORTS_APP}/",
    "/report/schwachstellen": f"/{REPORTS_APP}/schwachstellen",
    "/report/tickets": f"/{REPORTS_APP}/tickets",
}


def create_router(ctx: PortalContext) -> APIRouter:
    router = APIRouter()

    def forward(target: str) -> Callable[[Request], Response]:
        def moved(request: Request) -> Response:
            # Das Ziel steht fest; aus der Anfrage kommt nur der Zeitraum mit.
            query = request.url.query
            goal = target + (f"?{query}" if query else "")
            if ctx.current_session(request) is None:
                return ctx.login_redirect(goal)
            return RedirectResponse(goal, status_code=308)

        return moved

    for old, new in MOVED.items():
        router.add_api_route(old, forward(new), methods=["GET", "HEAD"], include_in_schema=False)
    return router
