"""Aufgaben: Zeitstrahl, Jahreskalender und Auslastung je Sachgebiet (seit 3.51.0).

Drei weitere Darstellungen neben „Zeilen je Person“ und „Kanban“, jeweils über zwölf Monate ab
dem Ersten des laufenden Monats. Die Rechnung steht in ``tasks/planning.py``.

Zeitstrahl und Kalender sieht, wer das Board des Sachgebiets sieht. Die Auslastung sehen nur
Admins und die Leitung des Sachgebiets (Verwaltung → Benutzer, Haken „Leitung“).
"""

from __future__ import annotations

from datetime import date, timedelta

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from ...repository import Session
from ...ui.kit import SessionDep
from .. import planning
from ..models import ARCHIVE_DAYS, Task
from .context import TasksContext

VIEW_TIMELINE = "zeitstrahl"
VIEW_CALENDAR = "kalender"
VIEW_LOAD = "auslastung"


def _day(raw: str) -> date | None:
    try:
        return date.fromisoformat(raw) if raw else None
    except ValueError:
        return None


def _month(raw: str) -> date | None:
    return _day(raw + "-01") if len(raw) == 7 else None


def create_router(ctx: TasksContext) -> APIRouter:
    router = APIRouter()
    repository = ctx.repository
    render = ctx.render

    def chosen_team(teams: list[str], wanted: str) -> str:
        folded = " ".join(wanted.split()).casefold()
        return next((t for t in teams if t.casefold() == folded), teams[0] if teams else "")

    def tasks_of(team: str) -> list[Task]:
        if not team:
            return []
        return repository.for_team(team, ctx.now() - timedelta(days=ARCHIVE_DAYS))

    def led_teams(session: Session) -> list[str]:
        """Sachgebiete, deren Auslastung dieser Benutzer sehen darf: Admins alle sichtbaren,
        sonst die, die er leitet."""
        return [team for team in ctx.visible_teams() if session.user.leads(team)]

    @router.get("/timeline", response_class=HTMLResponse)
    def timeline(request: Request, session: SessionDep, team: str = "") -> Response:
        teams = ctx.visible_teams()
        chosen = chosen_team(teams, team)
        win = planning.window(ctx.today())
        found = planning.timeline(tasks_of(chosen), win, ctx.labels())
        return render(
            request,
            "timeline.html",
            session,
            teams=teams,
            team=chosen,
            view=VIEW_TIMELINE,
            may_load=bool(chosen) and session.user.leads(chosen),
            win=win,
            months=[planning.month_label(first, short=True) for first in win.months],
            timeline=found,
            count=sum(len(lane.bars) for lane in found.lanes),
        )

    @router.get("/calendar", response_class=HTMLResponse)
    def calendar(
        request: Request, session: SessionDep, team: str = "", day: str = "", month: str = ""
    ) -> Response:
        teams = ctx.visible_teams()
        chosen = chosen_team(teams, team)
        win = planning.window(ctx.today())
        tasks = tasks_of(chosen)
        found = planning.year(tasks, win)
        picked_day = _day(day)
        if picked_day is not None and not win.contains(picked_day):
            picked_day = None
        picked_month = None if picked_day else _month(month)
        if picked_month is not None and not win.contains(picked_month):
            picked_month = None
        picked, planned = [], []
        if picked_day or picked_month:
            picked, planned = planning.chosen_tasks(
                tasks, found, day=picked_day, month=picked_month
            )
        return render(
            request,
            "calendar.html",
            session,
            teams=teams,
            team=chosen,
            view=VIEW_CALENDAR,
            may_load=bool(chosen) and session.user.leads(chosen),
            win=win,
            year=found,
            weekdays=planning.WEEKDAYS,
            picked_day=picked_day,
            picked_month=picked_month,
            picked_title=(
                picked_day.strftime("%d.%m.%Y")
                if picked_day
                else planning.month_label(picked_month)
                if picked_month
                else ""
            ),
            picked=picked,
            planned=planned,
        )

    @router.get("/load", response_class=HTMLResponse)
    def load(request: Request, session: SessionDep, team: str = "") -> Response:
        teams = led_teams(session)
        if not teams:
            raise StarletteHTTPException(status_code=403)
        wanted = " ".join(team.split()).casefold()
        if wanted and all(t.casefold() != wanted for t in teams):
            # Ein Sachgebiet, das der Benutzer nicht leitet (oder nicht sieht).
            raise StarletteHTTPException(status_code=403)
        chosen = chosen_team(teams, team)
        win = planning.window(ctx.today())
        people = [(person.id, person.label) for person in ctx.candidates(chosen)]
        rows = planning.load(tasks_of(chosen), win, people)
        return render(
            request,
            "load.html",
            session,
            teams=teams,
            team=chosen,
            view=VIEW_LOAD,
            may_load=True,
            win=win,
            months=[planning.month_label(first, short=True) for first in win.months],
            rows=rows,
            soon_days=planning.SOON_DAYS,
        )

    return router
