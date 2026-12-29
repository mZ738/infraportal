"""Monitoring: Seite „Alarmstatistik“ (was meldet am meisten?) und ihr CSV-Export."""

from __future__ import annotations

from datetime import datetime, timedelta
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from ... import csvexport
from ...config import SYSTEMS_APP
from ...db import utc_now
from ...ui.kit import SessionDep, sees
from ..alerthistory import (
    BY_ALERT,
    BY_TARGET,
    PERIODS,
    SORT_COUNT,
    SORTS,
    AlertStatistics,
    Row,
    ranking,
    span_text,
)
from ..maintenance_scope import SERVER_LABEL
from ..rules import SEVERITY_CRITICAL, SEVERITY_WARNING
from .context import MonitoringContext

SEVERITIES = (SEVERITY_CRITICAL, SEVERITY_WARNING)
SHOWN = 20
"""So viele Zeilen zeigt die Seite je Rangliste; alle stehen im CSV-Export."""


def create_router(ctx: MonitoringContext) -> APIRouter:
    router = APIRouter()
    statistics = AlertStatistics(ctx.database)

    def choose(days: str, severity: str, sort: str) -> tuple[int, str, str, datetime]:
        period = next((p for p in PERIODS if str(p) == days), PERIODS[1])
        return (
            period,
            severity if severity in SEVERITIES else "",
            sort if sort in SORTS else SORT_COUNT,
            utc_now() - timedelta(days=period),
        )

    @router.get("/statistics", response_class=HTMLResponse)
    def statistics_page(
        request: Request, session: SessionDep, days: str = "", severity: str = "", sort: str = ""
    ) -> Response:
        period, severity, sort, since = choose(days, severity, sort)
        entries = statistics.entries(since, severity)
        recorded = statistics.recorded_since()

        def query(**changed: str) -> str:
            values = {"days": str(period), "severity": severity, "sort": sort, **changed}
            return urlencode({key: value for key, value in values.items() if value})

        return ctx.render(
            request,
            "statistics.html",
            session,
            days=period,
            periods=PERIODS,
            severity=severity,
            severities=SEVERITIES,
            sort=sort,
            query=query,
            alerts=ranking(entries, since, BY_ALERT, sort),
            targets=ranking(entries, since, BY_TARGET, sort),
            total=len(entries),
            shown=SHOWN,
            span=span_text,
            recorded=recorded if recorded is not None and recorded > since else None,
            server_ids=(
                {name: system_id for system_id, name, _ in ctx.system_repository.names()}
                if sees(request, SYSTEMS_APP)
                else {}
            ),
            server_kind=SERVER_LABEL,
        )

    @router.get("/statistics.csv")
    def statistics_export(
        _: SessionDep, by: str = "", days: str = "", severity: str = "", sort: str = ""
    ) -> Response:
        period, severity, sort, since = choose(days, severity, sort)
        by = by if by == BY_TARGET else BY_ALERT
        rows = ranking(statistics.entries(since, severity), since, by, sort)
        mine, others, main = (
            ("Alarmart", "Ziele", "Häufigstes Ziel")
            if by == BY_ALERT
            else ("Server oder Ziel", "Alarmarten", "Häufigste Alarmart")
        )

        def minutes(value: timedelta) -> int:
            return round(value.total_seconds() / 60)

        def cells(row: Row) -> tuple[object, ...]:
            return (
                row.name,
                row.count,
                minutes(row.total),
                minutes(row.typical),
                row.open,
                row.others,
                row.main,
            )

        return csvexport.response(
            f"alarmstatistik-{'alarmarten' if by == BY_ALERT else 'ziele'}-{period}-tage.csv",
            (
                mine,
                "Alarme",
                "Dauer gesamt (Minuten)",
                "Dauer typisch (Minuten)",
                "Davon offen",
                others,
                main,
            ),
            (cells(row) for row in rows),
        )

    return router
