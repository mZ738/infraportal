"""Schwachstellen: Plugins und ihre Funde."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from ...db import utc_now
from ...ui.kit import SessionDep
from .context import VulnerabilitiesContext


def create_router(ctx: VulnerabilitiesContext) -> APIRouter:
    router = APIRouter()
    config = ctx.config
    repository = ctx.repository
    render = ctx.render

    @router.get("/plugins", response_class=HTMLResponse)
    def plugins(request: Request, session: SessionDep, q: str = "", severity: str = "") -> Response:
        query = q.strip()[:200].casefold()
        level = int(severity) if severity in ("1", "2", "3", "4") else None
        rows = [
            item
            for item in repository.plugins()
            if (not query or query in item.name.casefold() or query in item.cve.casefold())
            and (level is None or item.severity == level)
        ]
        return render(
            request, "plugins.html", session, plugins=rows, query=q.strip()[:200], level=level
        )

    @router.get("/plugins/{plugin_id}", response_class=HTMLResponse)
    def plugin(request: Request, session: SessionDep, plugin_id: int) -> Response:
        found = repository.plugin(plugin_id)
        if found is None:
            raise StarletteHTTPException(status_code=404)
        return render(
            request,
            "plugin.html",
            session,
            plugin=found,
            findings=repository.findings(config, plugin_id=plugin_id, with_output=True),
            now=utc_now(),
        )

    return router
