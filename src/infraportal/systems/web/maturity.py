"""Server / Systeme: Übersicht „Reifegrad“, ihr Export und der Zählerstand je Tag (seit 3.26.0)."""

from __future__ import annotations

import logging
from collections.abc import Callable
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from ... import csvexport, teamscope
from ...db import utc_now
from ...paging import page_url, paginate
from ...ui.kit import SessionDep
from ..maturity import (
    BAND_TITLES,
    CHECK_TITLES,
    Inputs,
    Rating,
    Summary,
    rate,
    summarize,
    weakest_first,
)
from ..maturity_store import MaturityStore
from .common import SERVER_PAGE_SIZE
from .context import SystemsContext

logger = logging.getLogger("infraportal.systems")
HISTORY_DAYS = 90


def create_router(
    ctx: SystemsContext,
) -> tuple[APIRouter, Callable[[], Summary], Callable[[], list[Rating]]]:
    """Der Router, eine Funktion, die den Stand von heute festhält und zurückgibt (für den
    Zeitplan), und eine, die die Bewertung aller Server liefert (für die Messwerte)."""
    router = APIRouter()
    store = MaturityStore(ctx.repository.database)
    zone = ctx.settings.display_timezone

    def ratings() -> list[Rating]:
        view = ctx.filtered("", "")
        inputs = Inputs(
            health=view.health,
            findings=view.findings,
            failed_ids=view.failed_ids,
            full_ids=view.full_ids,
            filling_ids=view.filling_ids,
            vulnerabilities=ctx.vulnerability_counts() if ctx.vulnerability_counts else None,
            details=store.details(),
        )
        return [rate(system, inputs) for system in view.systems]

    def record() -> Summary:
        """Zählerstand des Tages; ein zweiter Aufruf am selben Tag überschreibt den ersten."""
        summary = summarize(ratings())
        store.record(utc_now().astimezone(zone).date(), summary)
        return summary

    def chosen(band: str, check: str) -> tuple[list[Rating], Summary, str, str]:
        everything = ratings()
        band = band if band in BAND_TITLES else ""
        check = check if check in CHECK_TITLES else ""
        rows = [
            rating
            for rating in everything
            if (not band or rating.band == band) and (not check or rating.results[check] is False)
        ]
        return weakest_first(rows), summarize(everything), band, check

    @router.get("/reifegrad", response_class=HTMLResponse)
    def maturity_overview(
        request: Request, session: SessionDep, band: str = "", check: str = "", page: str = "1"
    ) -> Response:
        rows, summary, band, check = chosen(band, check)
        shown = paginate(len(rows), page, SERVER_PAGE_SIZE)
        base_query = {key: value for key, value in (("band", band), ("check", check)) if value}
        return ctx.render(
            request,
            "maturity.html",
            session,
            rows=rows[shown.start : shown.end],
            summary=summary,
            band=band,
            check=check,
            band_titles=BAND_TITLES,
            check_titles=CHECK_TITLES,
            history=store.history(HISTORY_DAYS),
            # Seit 4.7.0: Der Verlauf zählt über alle Sachgebiete (teamscope.OVERALL).
            history_note=teamscope.overall_note() if teamscope.overall_hidden() else "",
            page=shown,
            page_url=lambda number: page_url(base_query, number),
            export_url="reifegrad.csv" + ("?" + urlencode(base_query) if base_query else ""),
            link=lambda **changes: (
                "reifegrad"
                + (
                    "?" + urlencode({k: v for k, v in {**base_query, **changes}.items() if v})
                    if any({**base_query, **changes}.values())
                    else ""
                )
            ),
        )

    @router.get("/reifegrad.csv")
    def maturity_export(_: SessionDep, band: str = "", check: str = "") -> Response:
        rows, _summary, _band, _check = chosen(band, check)

        def cell(value: bool | None) -> str:
            return "" if value is None else "ja" if value else "nein"

        return csvexport.response(
            "reifegrad.csv",
            [
                "Server",
                "Reifegrad (%)",
                "Erfüllt",
                "Anwendbar",
                *CHECK_TITLES.values(),
                "Fehlende Angaben",
            ],
            [
                (
                    rating.system.name,
                    "" if rating.score is None else rating.score,
                    rating.passed,
                    rating.applicable,
                    *(cell(rating.results[key]) for key in CHECK_TITLES),
                    ", ".join(rating.missing_details),
                )
                for rating in rows
            ],
        )

    return router, record, ratings
