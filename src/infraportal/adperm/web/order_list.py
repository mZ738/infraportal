"""AD-Berechtigungen: die Liste der Aufträge."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from ...db import utc_now
from ...jobs import JOB_AD_ORDERS, last_runs
from ...ui.kit import SessionDep
from ..verify import order_state
from .context import AdpermContext


def create_router(ctx: AdpermContext) -> APIRouter:
    router = APIRouter()
    repository = ctx.repository
    render = ctx.render
    late_hours = ctx.ad.order_late_hours

    @router.get("/orders", response_class=HTMLResponse)
    def orders(request: Request, session: SessionDep) -> Response:
        now = utc_now()
        found = repository.orders()
        return render(
            request,
            "orders.html",
            session,
            orders=[(order, order_state(order, late_hours, now)) for order in found],
            late_hours=late_hours,
            last_run=last_runs(ctx.database).get(JOB_AD_ORDERS) if late_hours else None,
        )

    return router
