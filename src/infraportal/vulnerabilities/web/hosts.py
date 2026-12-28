"""Schwachstellen: Server und ihre Funde."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from ...db import utc_now
from ...ui.kit import SessionDep
from ..repository import STATE_FIXED, STATE_OPEN
from .common import (
    SEVERITIES,
)
from .context import VulnerabilitiesContext


def create_router(ctx: VulnerabilitiesContext) -> APIRouter:
    router = APIRouter()
    config = ctx.config
    repository = ctx.repository
    render = ctx.render

    @router.get("/hosts", response_class=HTMLResponse)
    def hosts(request: Request, session: SessionDep, q: str = "", only: str = "") -> Response:
        query = q.strip()[:200].casefold()
        rows = [
            item
            for item in repository.hosts()
            if (not query or query in item.name.casefold() or query in item.ip)
            and (only != "unknown" or item.system_id is None)
        ]
        rows.sort(key=lambda item: [-item.counts.get(level, 0) for level in SEVERITIES])
        return render(request, "hosts.html", session, hosts=rows, query=q.strip()[:200], only=only)

    @router.get("/hosts/{host_id}", response_class=HTMLResponse)
    def host(request: Request, session: SessionDep, host_id: int) -> Response:
        found = repository.host(host_id)
        if found is None:
            raise StarletteHTTPException(status_code=404)
        return render(
            request,
            "host.html",
            session,
            host=found,
            open_findings=repository.findings(
                config, state=STATE_OPEN, host_id=host_id, with_output=True
            ),
            fixed_findings=repository.findings(config, state=STATE_FIXED, host_id=host_id),
            now=utc_now(),
        )

    return router
