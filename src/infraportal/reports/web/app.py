"""Berichte: eine eigene Anwendung unter /reports/ (seit 3.30.0).

Bis 3.29 standen die Berichte als Seiten des Portals unter „Mehr → Berichte“ (/report).
Die Anwendung hat damit Kachel,
Eintrag in der Leiste und ein eigenes Recht. Sie liest die Zahlen der anderen Anwendungen und
schreibt nur die Anmerkung zu einem Bericht (``/anmerkung``, mit der Rolle „Benutzer“).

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

from ...audit import AuditLog
from ...audit import note as audit_note
from ...config import MONITORING_APP, REPORTS_APP, TICKETBOARD_APP, VULNERABILITIES_APP, Settings
from ...db import Database, utc_now
from ...repository import Session
from ...scope import NAV_SCOPE_KEY
from ...teams import MAX_TEAM_LENGTH, team_param
from ...ticketboard.states import StateRepository
from ...ui.kit import (
    can_write,
    install_error_page,
    install_security,
    make_templates,
    page_context,
    sees,
)
from ..kinds import KINDS, team_query
from ..notes import MAX_TEXT, NoteStore, writable
from ..period import Period, period_nav, read_period
from ..summary import team_choices
from . import notes, overview, summary, tickets, vuln
from .common import (
    _MAX_BODY_BYTES,
    _PACKAGE_DIR,
    FLASH,
    OVERVIEW,
    PREFIX,
    SUMMARY,
    TICKETS,
    VULN,
)
from .context import ReportsContext


def create_app(settings: Settings, database: Database, audit: AuditLog | None = None) -> FastAPI:
    app = FastAPI(title="Berichte", docs_url=None, redoc_url=None, openapi_url=None)
    templates = make_templates(_PACKAGE_DIR, PREFIX, settings.display_timezone, database=database)
    app.mount("/static", StaticFiles(directory=_PACKAGE_DIR / "static"), name="static")
    install_security(app, PREFIX, _MAX_BODY_BYTES)
    install_error_page(app, templates)
    states = StateRepository(database)
    store = NoteStore(database)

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
        status_code: int = 200,
        **context: object,
    ) -> Response:
        now = utc_now().astimezone(settings.display_timezone)
        kind = next(kind for kind in KINDS.values() if kind.path == (path or "/"))
        return templates.TemplateResponse(
            request,
            name,
            {
                **page_context(request, session, FLASH),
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
                "note": store.get(kind, period, team),
                "note_writable": can_write(request) and writable(team),
                "note_needs_team": can_write(request) and kind.by_team and not writable(team),
                "max_note": MAX_TEXT,
                **context,
            },
            status_code=status_code,
        )

    def chosen(request: Request) -> Period:
        today = utc_now().astimezone(settings.display_timezone).date()
        return read_period(request.query_params, today)

    def chosen_team(request: Request) -> str:
        team = " ".join(team_param(request.query_params).split())[:MAX_TEAM_LENGTH]
        return team if team and team in team_choices(database) else ""

    def period_of(key: str) -> Period | None:
        today = utc_now().astimezone(settings.display_timezone).date()
        found = read_period({"week" if "W" in key else "month": key}, today)
        return found if found.key == key else None

    def note(request: Request, session: Session, action: str, target: str) -> None:
        audit_note(request, audit, session.user.username, action, target=target)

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
        teams=lambda: team_choices(database),
        period_of=period_of,
        notes=store,
        note=note,
        allowed_apps=allowed_apps,
    )
    app.include_router(overview.create_router(ctx))
    app.include_router(vuln.create_router(ctx))
    app.include_router(tickets.create_router(ctx))
    app.include_router(summary.create_router(ctx))
    app.include_router(notes.create_router(ctx))
    return app
