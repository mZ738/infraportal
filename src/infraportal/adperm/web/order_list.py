"""AD-Berechtigungen: die Liste der Aufträge."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from ...ui.kit import SessionDep
from .context import AdpermContext


def create_router(ctx: AdpermContext) -> APIRouter:
    router = APIRouter()
    repository = ctx.repository
    render = ctx.render

    @router.get("/orders", response_class=HTMLResponse)
    def orders(request: Request, session: SessionDep) -> Response:
        return render(request, "orders.html", session, orders=repository.orders())

    return router
