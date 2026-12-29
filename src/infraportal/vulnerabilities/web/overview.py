"""Schwachstellen: Übersicht."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from ... import teamscope
from ...db import utc_now
from ...ui.kit import SessionDep
from ..repository import STATE_FIXED, STATE_OPEN
from .common import (
    ALL,
    SEVERITIES,
    TAB_AUTO,
    TAB_MANUAL,
)
from .context import VulnerabilitiesContext


def create_router(ctx: VulnerabilitiesContext) -> APIRouter:
    router = APIRouter()
    config = ctx.config
    repository = ctx.repository
    render = ctx.render

    @router.get("/", response_class=HTMLResponse)
    def overview(request: Request, session: SessionDep) -> Response:
        now = utc_now()
        open_findings = repository.findings(config, state=STATE_OPEN, limit=ALL)
        counts: dict[str, dict[int, int]] = {
            kind: dict.fromkeys(SEVERITIES, 0) for kind in (TAB_MANUAL, TAB_AUTO, "overdue")
        }
        for item in open_findings:
            kind = TAB_AUTO if item.automatic else TAB_MANUAL
            counts[kind][item.severity] = counts[kind].get(item.severity, 0) + 1
            if item.overdue(now):
                counts["overdue"][item.severity] = counts["overdue"].get(item.severity, 0) + 1
        days: dict[str, dict[int, int]] = {}
        for day, severity, _automatic, number in repository.daily(30):
            days.setdefault(day, {})
            days[day][severity] = days[day].get(severity, 0) + number
        ordered = sorted(days.items())
        return render(
            request,
            "overview.html",
            session,
            counts=counts,
            total=len(open_findings),
            fixed=repository.count(STATE_FIXED),
            accepted=repository.accepted_count(),
            first=ordered[0] if ordered else None,
            last=ordered[-1] if ordered else None,
            days=ordered,
            changes=repository.changes(30),
            hosts=len(repository.hosts()),
            # Seit 4.7.0: Der Verlauf zählt über alle Sachgebiete (teamscope.OVERALL).
            history_note=teamscope.overall_note() if teamscope.overall_hidden() else "",
        )

    return router
