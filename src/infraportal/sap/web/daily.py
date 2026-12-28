"""SAP: Tagescheck, als Seite und als CSV."""

from __future__ import annotations

from datetime import date, timedelta

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from ... import csvexport
from ...db import utc_now
from ...ui.kit import SessionDep
from ..models import LEVEL_STALE, LEVEL_TITLES, DayCheck, SapSystem
from .common import DAY_CHOICES, MAX_FINDINGS
from .context import SapContext


def create_router(ctx: SapContext) -> APIRouter:
    router = APIRouter()
    config, repository, render = ctx.config, ctx.repository, ctx.render

    def day_grid(days: int) -> tuple[list[date], list[tuple[SapSystem, list[DayCheck | None]]]]:
        """Tagescheck: Tage (alt nach neu) und je System die Ampel je Tag.

        Heute zählt zusätzlich der Stand jetzt, damit „veraltet“ auch ohne neuen Bericht
        erscheint; ein Tag ohne Eintrag hatte keinen Bericht.
        """
        now = utc_now()
        today = repository.job_day(now)
        dates = [today - timedelta(days=offset) for offset in range(days - 1, -1, -1)]
        stored = repository.days(dates[0].isoformat())
        rows: list[tuple[SapSystem, list[DayCheck | None]]] = []
        for system in repository.systems():
            by_day = stored.get(system.id, {})
            cells: list[DayCheck | None] = [by_day.get(day.isoformat()) for day in dates]
            live = system.level(now, config)
            if live == LEVEL_STALE:
                before = cells[-1]
                cells[-1] = DayCheck(LEVEL_STALE, before.problems if before else ())
            rows.append((system, cells))
        return dates, rows

    @router.get("/tagescheck", response_class=HTMLResponse)
    def daily(request: Request, session: SessionDep, days: int = 14) -> Response:
        days = days if days in DAY_CHOICES else 14
        dates, rows = day_grid(days)
        findings = [
            (day, system, cell)
            for index, day in reversed(list(enumerate(dates)))
            for system, cells in rows
            if (cell := cells[index]) is not None and cell.problems
        ]
        return render(
            request,
            "daily.html",
            session,
            dates=dates,
            rows=rows,
            days=days,
            day_choices=DAY_CHOICES,
            findings=findings[:MAX_FINDINGS],
            more=max(0, len(findings) - MAX_FINDINGS),
        )

    @router.get("/tagescheck.csv")
    def daily_export(_: SessionDep, days: int = 14) -> Response:
        days = days if days in DAY_CHOICES else 14
        dates, rows = day_grid(days)
        return csvexport.response(
            "sap-tagescheck.csv",
            ("SID", "Tag", "Stufe", "Befunde"),
            (
                (
                    system.sid,
                    day.isoformat(),
                    LEVEL_TITLES[cell.level] if cell else "kein Bericht",
                    "; ".join(cell.problems) if cell else "",
                )
                for system, cells in rows
                for day, cell in zip(dates, cells, strict=True)
            ),
        )

    return router
