"""Berichte: eine eigene Anwendung unter /reports/ (seit 3.30.0).

Bis 3.29 standen die Berichte als Seiten des Portals unter „Mehr → Berichte“ (/report).
Die Anwendung hat damit Kachel,
Eintrag in der Leiste und ein eigenes Recht; sie liest nur.

- ``/``               Übersicht: das Wichtigste und die Zahlen je Anwendung
- ``/schwachstellen`` Schwachstellenbericht, nur mit Zugriff auf die Anwendung Schwachstellen
- ``/tickets``        Ticketbericht, nur mit Zugriff auf die Ticket-Übersicht
- ``/zusammenfassung`` Management-Summary (seit 3.68.0), ``/zusammenfassung.pdf`` als Datei

Jeder Bericht zeigt nur Anwendungen, die eingeschaltet sind und die der Benutzer öffnen darf.
"""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from ...config import MONITORING_APP, REPORTS_APP, TICKETBOARD_APP, VULNERABILITIES_APP, Settings
from ...db import Database, utc_now
from ...repository import Session
from ...scope import NAV_SCOPE_KEY
from ...teams import MAX_TEAM_LENGTH, team_param
from ...ticketboard.states import StateRepository
from ...ui.kit import (
    install_error_page,
    install_security,
    make_templates,
    page_context,
    sees,
)
from ..kinds import KINDS, team_query
from ..period import Period, period_nav, read_period
from ..summary import team_choices
from . import overview, summary, tickets, vuln
from .common import _MAX_BODY_BYTES, _PACKAGE_DIR, OVERVIEW, PREFIX, SUMMARY, TICKETS, VULN
from .context import ReportsContext


def create_app(settings: Settings, database: Database) -> FastAPI:
    app = FastAPI(title="Berichte", docs_url=None, redoc_url=None, openapi_url=None)
    templates = make_templates(_PACKAGE_DIR, PREFIX, settings.display_timezone, database=database)
    app.mount("/static", StaticFiles(directory=_PACKAGE_DIR / "static"), name="static")
    install_security(app, PREFIX, _MAX_BODY_BYTES)
    install_error_page(app, templates)
    states = StateRepository(database)

    def tabs(request: Request) -> list[tuple[str, str]]:
        """Die Berichte, die dieser Benutzer öffnen darf: (Titel, Pfad unter der Anwendung)."""
        found = [("Übersicht", OVERVIEW), ("Management-Summary", SUMMARY)]
        if sees(request, VULNERABILITIES_APP):
            found.append(("Schwachstellen", VULN))
        if sees(request, TICKETBOARD_APP):
            found.append(("Tickets", TICKETS))
        return found

    def require(request: Request, app_id: str) -> None:
        if not sees(request, app_id):
            raise StarletteHTTPException(status_code=403)

    def page(
        request: Request,
        session: Session,
        name: str,
        path: str,
        period: Period,
        team: str = "",
        **context: object,
    ) -> Response:
        now = utc_now().astimezone(settings.display_timezone)
        kind = next(kind for kind in KINDS.values() if kind.path == (path or "/"))
        return templates.TemplateResponse(
            request,
            name,
            {
                **page_context(request, session, {}),
                "period": period,
                "pick": period_nav(period, now.date()),
                "created": now.strftime("%d.%m.%Y %H:%M"),
                "portal_title": settings.title,
                "report_path": PREFIX + (path or "/"),
                "tabs": tabs(request),
                "tab": path,
                "team": team,
                "kind": kind,
                "teams": team_choices(database) if kind.by_team else [],
                "report_extra": team_query(team),
                "abo": settings.is_enabled(MONITORING_APP),
                **context,
            },
        )

    def chosen(request: Request) -> Period:
        today = utc_now().astimezone(settings.display_timezone).date()
        return read_period(request.query_params, today)

    def chosen_team(request: Request) -> str:
        team = " ".join(team_param(request.query_params).split())[:MAX_TEAM_LENGTH]
        return team if team and team in team_choices(database) else ""

    def allowed_apps(request: Request) -> dict[str, tuple[str, str]]:
        nav = request.scope.get(NAV_SCOPE_KEY)
        return {
            entry.id: (entry.title, entry.href)
            for entry in (nav.apps if nav is not None else ())
            if entry.id != REPORTS_APP
        }

    ctx = ReportsContext(
        settings=settings,
        database=database,
        states=states,
        page=page,
        require=require,
        chosen=chosen,
        chosen_team=chosen_team,
        allowed_apps=allowed_apps,
    )
    app.include_router(overview.create_router(ctx))
    app.include_router(vuln.create_router(ctx))
    app.include_router(tickets.create_router(ctx))
    app.include_router(summary.create_router(ctx))
    return app
