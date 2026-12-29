"""Automic: ein Objekt mit seinem Verlauf und die Ranglisten."""

from __future__ import annotations

from datetime import UTC, datetime, time, timedelta

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from ...db import utc_now
from ...ui.kit import SessionDep
from ..charts import both_widths
from ..evaluate import STATS_RUNS, STATUS_FAILED, profile, seconds_of
from ..history import BEFORE_DAYS, KEEP_DAY_VALUES, RECENT_DAYS, quota, slower
from .common import duration
from .context import AutomicContext

CHART_RUNS = 100
"""So viele gelungene Läufe zeigt die Linie eines Objekts höchstens."""
FAILURES_SHOWN = 10
QUOTA_DAYS = 30
RANKING_SIZE = 20
RANKING_DAYS = (7, 30, 90)


def create_router(ctx: AutomicContext) -> APIRouter:
    repository, config, render, store = ctx.repository, ctx.config, ctx.render, ctx.history
    zone = ctx.zone
    router = APIRouter()

    @router.get("/jobs/verlauf", response_class=HTMLResponse)
    def job_page(request: Request, session: SessionDep, name: str = "") -> Response:
        """Ein Objekt; der Name steht als Parameter, weil er jedes Zeichen enthalten darf."""
        wanted = name.strip()[:200]
        newest = repository.runs_of(wanted, 1)
        days = store.days(wanted)
        if not newest and not days:
            raise StarletteHTTPException(status_code=404)
        good = repository.recent_ok(CHART_RUNS, [wanted]).get(wanted, [])
        stats = profile(good[:STATS_RUNS])
        medians = [(day.day, day.median) for day in days if day.median is not None]
        today = store.day_of(utc_now())
        runs_line = both_widths(
            [
                (
                    run.activation_time,
                    seconds_of(run),
                    f"{run.activation_time.astimezone(zone):%d.%m.%Y %H:%M}:"
                    f" {duration(seconds_of(run))}",
                )
                for run in reversed(good)
            ],
            zone,
            usual=stats.median if stats else None,
        )
        days_line = both_widths(
            [
                (
                    datetime.combine(day, time(), UTC),
                    median,
                    f"{day:%d.%m.%Y}: {duration(median)}",
                )
                for day, median in medians
            ],
            UTC,
            clock=False,
        )
        return render(
            request,
            "job.html",
            session,
            job_name=wanted,
            newest=newest[0] if newest else None,
            stats=stats,
            good=good,
            seconds_of=seconds_of,
            failures=repository.runs_of(wanted, FAILURES_SHOWN, STATUS_FAILED),
            quota_recent=quota(days, today - timedelta(days=QUOTA_DAYS - 1)),
            quota_all=quota(days, days[0].day) if days else None,
            quota_days=QUOTA_DAYS,
            days=days,
            slower=slower(wanted, medians, today),
            recent_days=RECENT_DAYS,
            before_days=BEFORE_DAYS,
            runs_line=runs_line,
            days_line=days_line,
            keep_days=config.keep_days,
            keep_day_values=max(KEEP_DAY_VALUES, config.keep_days),
        )

    @router.get("/ranglisten", response_class=HTMLResponse)
    def rankings(request: Request, session: SessionDep, tage: str = "30") -> Response:
        span = int(tage) if tage in {str(days) for days in RANKING_DAYS} else 30
        today = store.day_of(utc_now())
        return render(
            request,
            "rankings.html",
            session,
            span=span,
            spans=RANKING_DAYS,
            size=RANKING_SIZE,
            failing=store.most_failing(
                config.types, today - timedelta(days=span - 1), RANKING_SIZE
            ),
            slow=store.getting_slower(config.types, today, RANKING_SIZE),
            recent_days=RECENT_DAYS,
            before_days=BEFORE_DAYS,
        )

    return router
