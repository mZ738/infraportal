"""Seite „Laufzeiten“: Vorschau auf kürzere Laufzeiten öffentlicher Zertifikate."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from ...db import utc_now
from ...paging import page_url, paginate
from ..lifetimes import LEAD_DAYS, STAGES, efforts, public_certificates
from .common import LIST_PAGE_SIZE, ViewerDep
from .context import WebContext


def one_decimal(value: float) -> str:
    return f"{value:.1f}".replace(".", ",")


def create_router(ctx: WebContext) -> APIRouter:
    router = APIRouter()

    @router.get("/laufzeiten", response_class=HTMLResponse)
    def lifetimes_page(request: Request, session: ViewerDep, page: str = "1") -> Response:
        found = public_certificates(ctx.repository.list_certificates(), utc_now())
        rows, total = efforts(found)
        shown = paginate(len(found), page, LIST_PAGE_SIZE)
        return ctx.render(
            request,
            "lifetimes.html",
            session,
            stages=STAGES,
            lead_days=LEAD_DAYS,
            rows=rows,
            total=total,
            manual=rows[0],
            number=one_decimal,
            certificates=found[shown.start : shown.end],
            page=shown,
            page_url=lambda number: page_url({}, number),
        )

    return router
