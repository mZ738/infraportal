"""Schwachstellen: Funde mit Filtern und ihr Export."""

from __future__ import annotations

from datetime import datetime
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from ... import csvexport
from ...db import utc_now
from ...paging import page_url, paginate
from ...ui.kit import SessionDep
from ..config import SEVERITY_TITLES
from ..repository import STATE_FIXED, STATE_OPEN, Finding
from .common import (
    ALL,
    PAGE_SIZE,
    TAB_AUTO,
    TAB_FIXED,
    TAB_MANUAL,
    TABS,
)
from .context import VulnerabilitiesContext


def _flag(value: str) -> bool:
    return value in ("1", "true", "on")


def create_router(ctx: VulnerabilitiesContext) -> APIRouter:
    router = APIRouter()
    config = ctx.config
    repository = ctx.repository
    render = ctx.render
    local_datetime = ctx.local_datetime

    def select(
        tab: str, severity: str, overdue: str, exploit: str, external: str, q: str
    ) -> tuple[list[Finding], dict[str, str]]:
        """Funde nach den Filtern der Seite „Funde“ und dieselben Filter für die Adressen."""
        tab = tab if tab in TABS else TAB_MANUAL
        level = int(severity) if severity in ("1", "2", "3", "4") else None
        query = q.strip()[:200]
        found = repository.findings(
            config,
            state=STATE_FIXED if tab == TAB_FIXED else STATE_OPEN,
            automatic=None if tab == TAB_FIXED else tab == TAB_AUTO,
            severity=level,
            text=query,
            limit=ALL,
        )
        now = utc_now()
        if _flag(overdue):
            found = [item for item in found if item.overdue(now)]
        if _flag(exploit):
            found = [item for item in found if item.exploit]
        if _flag(external):
            found = [item for item in found if item.external]
        filters = {
            "tab": tab,
            "severity": str(level) if level else "",
            "overdue": "1" if _flag(overdue) else "",
            "exploit": "1" if _flag(exploit) else "",
            "external": "1" if _flag(external) else "",
            "q": query,
        }
        return found, {key: value for key, value in filters.items() if value}

    @router.get("/findings", response_class=HTMLResponse)
    def findings(
        request: Request,
        session: SessionDep,
        tab: str = TAB_MANUAL,
        severity: str = "",
        overdue: str = "",
        exploit: str = "",
        external: str = "",
        q: str = "",
        page: str = "1",
    ) -> Response:
        found, filters = select(tab, severity, overdue, exploit, external, q)
        shown = paginate(len(found), page, PAGE_SIZE)
        return render(
            request,
            "findings.html",
            session,
            findings=found[shown.start : shown.end],
            total=len(found),
            page=shown,
            page_url=lambda number: page_url(filters, number),
            filters=filters,
            tab=filters["tab"],
            now=utc_now(),
            export_query=urlencode(filters),
            tab_query=lambda key: urlencode({**filters, "tab": key}),
        )

    @router.get("/findings.csv")
    def findings_export(
        _: SessionDep,
        tab: str = TAB_MANUAL,
        severity: str = "",
        overdue: str = "",
        exploit: str = "",
        external: str = "",
        q: str = "",
    ) -> Response:
        found, _filters = select(tab, severity, overdue, exploit, external, q)

        def when(value: datetime | None) -> str:
            return local_datetime(value) if value else ""

        return csvexport.response(
            "schwachstellen.csv",
            (
                "Schwachstelle",
                "Plugin",
                "Server",
                "Schweregrad",
                "CVSS",
                "VPR",
                "CVE",
                "Exploit verfügbar",
                "Extern erreichbar",
                "Behebung",
                "Produkte",
                "Umgebung",
                "Erste Sichtung",
                "Frist",
                "Behoben am",
            ),
            (
                (
                    item.plugin_name,
                    item.plugin_id,
                    item.host,
                    SEVERITY_TITLES.get(item.severity, item.severity),
                    item.cvss if item.cvss is not None else "",
                    item.vpr if item.vpr is not None else "",
                    item.cve,
                    "ja" if item.exploit else "nein",
                    "ja" if item.external else "nein",
                    "automatisch" if item.automatic else "manuell",
                    item.products,
                    item.environment,
                    when(item.first_seen),
                    when(item.due),
                    when(item.fixed_at),
                )
                for item in found
            ),
        )

    return router
