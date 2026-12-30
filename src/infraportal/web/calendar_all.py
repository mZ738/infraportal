"""Kalender des Portals: die Seite ``/calendar`` mit einem Monatsraster für alle Quellen.

Zeigt in einem Raster, was in den Anwendungen ein Datum hat: Abläufe von Zertifikaten, Lizenzen
und Zugängen, Wartungsfenster und einmalige Wartungen, Fälligkeiten von Aufgaben. Die Einträge
liest ``calendar_sources.py``; Monate und Wochentage rechnet der Kalender der Zertifikate
(``certificates/calendar.py``), dessen Seite daneben bestehen bleibt.

Filter stehen in der Adresse und lassen sich so als Lesezeichen merken: ``monat`` (JJJJ-MM),
``aus`` (ausgeblendete Quellen, mit Komma), ``team`` (Sachgebiet) und ``meine`` (von den Aufgaben
nur die eigenen: verantwortlich oder mitwirkend).
"""

from __future__ import annotations

import calendar
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from .. import teamscope
from ..calendarfeed import FEED_ALL, CalendarFeeds
from ..certificates.calendar import (
    WEEKDAYS,
    add_months,
    month_key,
    month_title,
    now_local,
    parse_month,
)
from ..config import TASKS_APP
from ..db import utc_now
from ..scope import CALENDAR_PAGE
from .calendar_sources import CalendarSources, Entry, Source
from .context import PortalContext

MAX_PER_DAY = 3
"""So viele Einträge zeigt ein Tag im Raster; weitere klappen unter „+ n weitere“ auf. Ein
einzelner weiterer Eintrag steht gleich da: Der Knopf bräuchte dieselbe Zeile."""
MAX_TEAM = 100
MAX_SOURCES = 200
"""So viele Zeichen einer Liste von Quellen (``aus``, im Abo auch ``nur``) werden gelesen."""


@dataclass(frozen=True)
class DayCell:
    day: date
    in_month: bool
    today: bool
    entries: tuple[Entry, ...]

    @property
    def shown(self) -> tuple[Entry, ...]:
        if len(self.entries) <= MAX_PER_DAY + 1:
            return self.entries
        return self.entries[:MAX_PER_DAY]

    @property
    def more(self) -> tuple[Entry, ...]:
        return self.entries[len(self.shown) :]


@dataclass(frozen=True)
class Toggle:
    source: Source
    on: bool
    href: str
    """Dieselbe Seite mit dieser Quelle umgeschaltet."""


def month_grid(entries: list[Entry], month: date, today: date) -> list[list[DayCell]]:
    """Wochen von Montag bis Sonntag; Tage der Nachbarmonate bleiben ohne Einträge."""
    by_day: dict[date, list[Entry]] = {}
    for entry in entries:
        by_day.setdefault(entry.day, []).append(entry)
    weeks = calendar.Calendar(firstweekday=0).monthdatescalendar(month.year, month.month)
    return [
        [
            DayCell(
                day,
                day.month == month.month,
                day == today,
                tuple(by_day.get(day, ())) if day.month == month.month else (),
            )
            for day in week
        ]
        for week in weeks
    ]


def hidden_keys(raw: str, sources: tuple[Source, ...]) -> tuple[str, ...]:
    """Ausgeblendete Quellen aus ``?aus=``, in der Reihenfolge der Knöpfe; Unbekanntes fällt weg."""
    wanted = {part.strip().casefold() for part in raw.split(",")}
    return tuple(source.key for source in sources if source.key in wanted)


def wants_mine(raw: str) -> bool:
    """``?meine=1``: von den Aufgaben nur die eigenen. Alles andere gilt als nicht angegeben."""
    return raw.strip() == "1"


def clean_team(raw: str) -> str:
    """Sachgebiet aus der Adresse: begrenzt, Leerraum zusammengezogen."""
    return " ".join(raw[:MAX_TEAM].split())


def team_names(listed: Iterable[str], entries: Iterable[Entry]) -> list[str]:
    """Sachgebiete zur Auswahl: die gepflegten und die der Einträge, jeweils nur die, die die
    laufende Anfrage (oder das Abo) sehen darf (``teamscope``)."""
    found: dict[str, str] = {}
    for team in [*listed, *(entry.team for entry in entries)]:
        clean = " ".join(team.split())
        if clean and teamscope.allows(clean):
            found.setdefault(clean.casefold(), clean)
    return sorted(found.values(), key=str.casefold)


def create_router(ctx: PortalContext, sources: CalendarSources) -> APIRouter:
    router = APIRouter()
    settings = ctx.settings
    feeds = CalendarFeeds(ctx.database)

    def address(month: date, off: tuple[str, ...], team: str, mine: bool, *, current: date) -> str:
        """Adresse der Seite mit diesen Filtern; Vorgaben stehen nicht in der Adresse."""
        query: dict[str, str] = {}
        if month != current:
            query["monat"] = month_key(month)
        if off:
            query["aus"] = ",".join(off)
        if team:
            query["team"] = team
        if mine:
            query["meine"] = "1"
        return CALENDAR_PAGE + ("?" + urlencode(query) if query else "")

    def team_choices(entries: list[Entry]) -> list[str]:
        """Sachgebiete zur Auswahl: die gepflegten (ein Eingeschränkter bekommt nur seine) und
        die der Einträge dieses Monats."""
        return team_names(ctx.suggestion_store.for_forms().get("team", []), entries)

    @router.get(CALENDAR_PAGE, response_class=HTMLResponse)
    def calendar_page(
        request: Request, monat: str = "", aus: str = "", team: str = "", meine: str = ""
    ) -> Response:
        session = ctx.current_session(request)
        if session is None:
            query = request.url.query
            return ctx.login_redirect(CALENDAR_PAGE + (f"?{query}" if query else ""))
        user = session.user
        today = now_local(utc_now(), settings.display_timezone)
        current = today.replace(day=1)
        month = parse_month(monat[:7], today)
        last = add_months(month, 1).replace(day=1) - date.resolution
        available = sources.available(user)
        off = hidden_keys(aus[:MAX_SOURCES], available)
        active = tuple(source for source in available if source.key not in off)
        # Ohne die Quelle Aufgaben hat „nur meine“ nichts einzuengen.
        has_tasks = any(source.app == TASKS_APP for source in active)
        mine = has_tasks and wants_mine(meine)
        entries = sources.entries(user, active, month, last, mine=mine)
        teams = team_choices(entries)
        wanted = clean_team(team).casefold()
        chosen = next((name for name in teams if name.casefold() == wanted), "")
        if chosen:
            entries = [entry for entry in entries if entry.in_team(chosen)]
        toggles = [
            Toggle(
                source,
                source.key not in off,
                address(
                    month,
                    tuple(s.key for s in available if (s.key in off) != (s.key == source.key)),
                    chosen,
                    mine,
                    current=current,
                ),
            )
            for source in available
        ]
        return ctx.render(
            request,
            "portal_calendar.html",
            session,
            active="calendar",
            page=CALENDAR_PAGE,
            sources=available,
            toggles=toggles,
            off=",".join(off),
            teams=teams,
            team=chosen,
            has_tasks=has_tasks,
            mine=mine,
            mine_href=address(month, off, chosen, not mine, current=current),
            month_key=month_key(month),
            month_title=month_title(month),
            weekdays=WEEKDAYS,
            weeks=month_grid(entries, month, today),
            total=len(entries),
            previous=address(add_months(month, -1), off, chosen, mine, current=current),
            following=address(add_months(month, 1), off, chosen, mine, current=current),
            today_href=address(current, off, chosen, mine, current=current),
            is_current=month == current,
            filtered=bool(off or chosen or mine),
            unfiltered=address(month, (), "", False, current=current),
            feed=feeds.state(user.id, FEED_ALL) if available else None,
            feed_form=f"/account/kalender/{FEED_ALL}",
            feed_open=request.query_params.get("msg") == "feed_revoked",
        )

    return router
