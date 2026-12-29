"""Automic: Dienste, Vorlagen, gemeinsame Helfer und die Router (Oberfläche seit 3.40.0)."""

from __future__ import annotations

from collections.abc import Callable, Iterable

from fastapi import FastAPI, Request
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles

from ... import teamscope
from ...alertnotes import AlertNotes
from ...audit import AuditLog
from ...audit import note as audit_note
from ...config import AUTOMIC_APP, SYSTEMS_APP, Settings
from ...db import Database, utc_now
from ...repository import Session
from ...ui.kit import (
    install_error_page,
    install_security,
    make_templates,
    page_context,
    sees,
)
from ..agents import AgentServer, ServerIndex, ServerSource
from ..client import Transport
from ..evaluate import STATE_TITLES, evaluate
from ..evaluate import state_of as run_state
from ..reported import ReportedChecks
from ..repository import AutomicRepository
from ..sync import AutomicSync
from . import fetches, history, jobs, overview, run_actions, runs, start
from .common import (
    _FLASH,
    _MAX_BODY_BYTES,
    _PACKAGE_DIR,
    PREFIX,
    duration,
    logger,
    startable_for_request,
)
from .context import AutomicContext


def create_app(
    settings: Settings,
    database: Database,
    *,
    audit: AuditLog | None = None,
    transport: Transport | None = None,
    alert_notes: AlertNotes | None = None,
    servers: ServerSource | None = None,
    reported: ReportedChecks | None = None,
) -> FastAPI:
    """``servers`` (seit 4.13.0): die Server der Anwendung Server / Systeme, über die ein
    Agent zu seinem Server findet (``agents.py``). Die Oberfläche reicht sie herein, weil
    die Anwendungen einander nicht kennen; ohne sie gibt es keine Zuordnung. Wo der Servername
    im Namen des Agenten steht, sagen seit 5.0.0 zwei Einstellungen (``config.agent_…``)."""
    config = settings.automic
    repository = AutomicRepository(database)
    sync = AutomicSync(database, config, transport=transport, zone=settings.display_timezone)
    app = FastAPI(title="Automic", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.repository = repository
    app.state.sync = sync
    app.state.evaluate = lambda: evaluate(repository, config, utc_now())

    def index_of(found: Iterable[AgentServer]) -> ServerIndex:
        """Seit 5.0.0: mit der eingestellten Regel, für Seiten und Messwerte dieselbe."""
        return ServerIndex(
            found, separator=config.agent_separator, parts_before_name=config.agent_parts
        )

    # Seit 4.13.0: für die Messwerte (Label server_id an den Alarmen).
    app.state.server_index = lambda: index_of(servers() if servers is not None else ())

    templates = make_templates(_PACKAGE_DIR, PREFIX, settings.display_timezone, database=database)
    templates.env.filters["duration"] = duration
    templates.env.globals["state_titles"] = STATE_TITLES
    templates.env.globals["state_of"] = run_state
    # Seit 3.45.0: Sachgebiet nach Regel, angezeigt nur, wenn Regeln eingestellt sind.
    templates.env.globals["team_of"] = config.team_of if config.team_rules else None
    app.mount("/static", StaticFiles(directory=_PACKAGE_DIR / "static"), name="static")
    install_security(app, PREFIX, _MAX_BODY_BYTES)

    def agent_server(request: Request) -> Callable[[str], AgentServer | None]:
        """Seit 4.13.0: Agent → Server für diese Anfrage. Nur wer die Anwendung Server / Systeme
        öffnen darf, bekommt eine Zuordnung; ``servers`` liest in der Anfrage und liefert einem
        auf Sachgebiete Eingeschränkten deshalb nur seine Server (teamscope). Gelesen wird
        erst, wenn eine Seite einen Agenten zeigt, und dann einmal."""
        if servers is None or not sees(request, SYSTEMS_APP):
            return lambda agent: None
        source = servers
        index: list[ServerIndex] = []

        def find(agent: str) -> AgentServer | None:
            if not index:
                index.append(index_of(source()))
            return index[0].find(agent)

        return find

    def render(
        request: Request, name: str, session: Session, *, status_code: int = 200, **context: object
    ) -> Response:
        return templates.TemplateResponse(
            request,
            name,
            {
                **page_context(request, session, _FLASH),
                "configured": config.enabled,
                "awi_url": config.awi_url,
                "startable": startable_for_request(config),
                "startable_hidden": teamscope.current() is not None,
                "shown_types": config.types,
                "is_admin": session.user.is_admin,
                "agent_server": agent_server(request),
                "systems_prefix": f"/{SYSTEMS_APP}",
                **context,
            },
            status_code=status_code,
        )

    install_error_page(app, templates)

    def note(request: Request, session: Session, action: str, target: str, outcome: str) -> None:
        logger.info("%s: %s von %s (%s)", action, target, session.user.username, outcome)
        audit_note(request, audit, session.user.username, action, target=target, outcome=outcome)

    def labelled(name: str) -> str:
        """Seit 3.58.0: „Beschreibung (OBJEKT)“, ohne Beschreibung nur der Name."""
        text = repository.start_descriptions().get(name, "")
        return f"{text} ({name})" if text else name

    ctx = AutomicContext(
        app=settings.app(AUTOMIC_APP),
        config=config,
        repository=repository,
        sync=sync,
        history=sync.history,
        zone=settings.display_timezone,
        render=render,
        note=note,
        labelled=labelled,
        alert_notes=alert_notes,
        servers=servers,
        reported=reported,
    )
    # Feste Pfade vor den Pfaden mit Nummer; Abbrechen und Neustart (seit 3.67.0) nach dem Lauf.
    app.include_router(overview.create_router(ctx))
    app.include_router(jobs.create_router(ctx))
    app.include_router(history.create_router(ctx))
    app.include_router(runs.create_router(ctx))
    app.include_router(run_actions.create_router(ctx))
    app.include_router(start.create_router(ctx))
    app.include_router(fetches.create_router(ctx))
    return app
