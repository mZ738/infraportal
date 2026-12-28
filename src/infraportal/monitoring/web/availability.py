"""Monitoring: Seite „Verfügbarkeit“ und ihr CSV-Export (seit 3.11.0)."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from ... import csvexport
from ...config import SYSTEMS_APP
from ...ui.kit import SessionDep
from ..availability import Availability, AvailabilityRepository
from .context import MonitoringContext


def percent_text(value: float | None) -> str:
    """Zwei Stellen, abgeschnitten: Ein Ausfall soll nie als 100,00 erscheinen."""
    if value is None:
        return "—"
    return f"{int(value * 100) / 100:.2f}".replace(".", ",")


def create_router(ctx: MonitoringContext) -> APIRouter:
    router = APIRouter()
    settings, render = ctx.settings, ctx.render
    repository = AvailabilityRepository(ctx.database)

    def choose(month: str) -> tuple[str, list[str], list[Availability]]:
        months = repository.months()
        chosen = month if month in months else (months[0] if months else "")
        return chosen, months, repository.month(chosen) if chosen else []

    @router.get("/availability", response_class=HTMLResponse)
    def availability_page(request: Request, session: SessionDep, month: str = "") -> Response:
        chosen, months, rows = choose(month)
        return render(
            request,
            "availability.html",
            session,
            month=chosen,
            months=months,
            rows=rows,
            percent=percent_text,
            systems_enabled=settings.is_enabled(SYSTEMS_APP),
        )

    @router.get("/availability.csv")
    def availability_export(_: SessionDep, month: str = "") -> Response:
        chosen, _months, rows = choose(month)
        return csvexport.response(
            f"verfuegbarkeit-{chosen or 'leer'}.csv",
            (
                "Server",
                "Verfügbarkeit (%)",
                "Ausfall (Minuten)",
                "Gemessen (Minuten)",
                "Wartung (Minuten)",
                "Tage",
            ),
            (
                (r.server, percent_text(r.percent), r.down, r.samples, r.maintenance, r.days)
                for r in rows
            ),
        )

    return router
