"""Seite „Kalender“ (seit 3.68.0): Abläufe im Monatsraster, Zeitstrahl über zwölf Monate, Abo."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from ...calendarfeed import FEED_CERTIFICATES, CalendarFeeds
from ...db import utc_now
from ..calendar import (
    STRIP_BASE,
    STRIP_HEIGHT,
    STRIP_WIDTH,
    WEEKDAYS,
    add_months,
    month_grid,
    month_key,
    month_title,
    now_local,
    parse_month,
    year_strip,
)
from .common import ViewerDep
from .context import WebContext


def create_router(ctx: WebContext) -> APIRouter:
    router = APIRouter()
    feeds = CalendarFeeds(ctx.repository.database)

    @router.get("/kalender", response_class=HTMLResponse)
    def calendar_page(request: Request, session: ViewerDep, monat: str = "") -> Response:
        tz = ctx.settings.display_timezone
        today = now_local(utc_now(), tz)
        month = parse_month(monat[:7], today)
        current = today.replace(day=1)
        certificates = ctx.repository.list_certificates()
        return ctx.render(
            request,
            "calendar.html",
            session,
            month=month,
            month_title=month_title(month),
            weekdays=WEEKDAYS,
            weeks=month_grid(certificates, month, today, tz),
            previous=month_key(add_months(month, -1)),
            following=month_key(add_months(month, 1)),
            today_key=month_key(current),
            is_current=month == current,
            strip=year_strip(certificates, current, month, tz),
            strip_width=STRIP_WIDTH,
            strip_height=STRIP_HEIGHT,
            strip_base=STRIP_BASE,
            feed=feeds.state(session.user.id, FEED_CERTIFICATES),
            feed_form=f"/account/kalender/{FEED_CERTIFICATES}",
            # Der Knopf „Kalender-Abo“ ist zu; offen nur, wenn die Seite von „Abo beenden“
            # zurückkommt (web/calendar_feed.py leitet mit dieser Meldung hierher).
            feed_open=request.query_params.get("msg") == "feed_revoked",
        )

    return router
