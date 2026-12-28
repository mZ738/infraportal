"""Automic: Liste der Läufe und ein Lauf mit seiner Ausgabe."""

from __future__ import annotations

from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, Query, Request
from fastapi.responses import HTMLResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from ...db import utc_now
from ...paging import page_url, paginate
from ...ui.kit import SessionDep
from ..client import AutomicError, ReportInfo, ReportText, report_type_ok
from ..evaluate import STATE_TITLES, STATS_RUNS, profile
from ..evaluate import state_of as run_state
from . import run_actions
from .common import PAGE_SIZE, TYPES_ALL
from .context import AutomicContext


def create_router(ctx: AutomicContext) -> APIRouter:
    repository, config, sync, render = ctx.repository, ctx.config, ctx.sync, ctx.render
    router = APIRouter()

    @router.get("/runs", response_class=HTMLResponse)
    def runs(
        request: Request,
        session: SessionDep,
        state: str = "",
        kind_filter: Annotated[str, Query(alias="type")] = "",
        q: str = "",
        hours: str = "24",
        page: str = "1",
    ) -> Response:
        span = int(hours) if hours in ("1", "6", "24", "72", "168") else 24
        kind = kind_filter.strip().upper()[:20]
        if kind == TYPES_ALL.upper():
            wanted: list[str] | None = None
        elif kind:
            wanted = [kind]
        else:
            wanted = list(config.types)
        query = q.strip()[:200]
        found = repository.runs_since(utc_now() - timedelta(hours=span), types=wanted)
        if state in STATE_TITLES:
            found = [run for run in found if run_state(run) == state]
        if query:
            needle = query.casefold()
            found = [run for run in found if needle in run.name.casefold()]
        filters = {
            "state": state if state in STATE_TITLES else "",
            "type": kind_filter.strip()[:20],
            "q": query,
            "hours": str(span) if span != 24 else "",
        }
        filters = {key: value for key, value in filters.items() if value}
        shown = paginate(len(found), page, PAGE_SIZE)
        return render(
            request,
            "runs.html",
            session,
            runs=found[shown.start : shown.end],
            total=len(found),
            page=shown,
            page_url=lambda number: page_url(filters, number),
            filters=filters,
            span=span,
            now=utc_now(),
            type_choices=sorted(set(config.types) | {"REPORT", "C_HOSTG", "C_PERIOD"}),
            all_types=TYPES_ALL,
        )

    @router.get("/runs/{run_id}", response_class=HTMLResponse)
    def run_page(request: Request, session: SessionDep, run_id: str, report: str = "") -> Response:
        """Seit 3.50.0: ein Lauf mit seiner Ausgabe. Die Reports holt erst dieser Aufruf aus
        Automic, nichts davon wird gespeichert. Nur für Läufe, die das Portal gelesen hat."""
        if not (run_id.isascii() and run_id.isdigit() and len(run_id) <= 12):
            raise StarletteHTTPException(status_code=404)
        run = repository.run(int(run_id))
        if run is None:
            raise StarletteHTTPException(status_code=404)
        wanted = report.strip().upper()
        if wanted and not report_type_ok(wanted):
            raise StarletteHTTPException(status_code=404)
        kinds: list[ReportInfo] = []
        content: ReportText | None = None
        problem = ""
        if config.enabled:
            try:
                kinds = sync.client.reports(run.run_id)
                listed = {kind.type: kind for kind in kinds}
                if wanted and wanted in listed and listed[wanted].stored:
                    content = sync.client.report(run.run_id, wanted)
                elif wanted:
                    problem = f"Den Report {wanted} gibt es für diesen Lauf nicht über die API."
            except AutomicError as exc:
                problem = f"Die Ausgabe ließ sich nicht lesen: {exc}"
        return render(
            request,
            "run.html",
            session,
            run=run,
            kinds=kinds,
            wanted=wanted,
            content=content,
            problem=problem,
            now=utc_now(),
            stats=profile(repository.recent_ok(STATS_RUNS, [run.name]).get(run.name, [])),
            actions=run_actions.allowed(run),
            new_run=request.query_params.get("neu", "")[:12],
        )

    return router
