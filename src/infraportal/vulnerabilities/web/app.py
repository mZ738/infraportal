"""Schwachstellen (seit 3.5.0): Dienste, Vorlagen, gemeinsame Helfer und die Router."""

from __future__ import annotations

from collections.abc import Callable

from fastapi import FastAPI, Request
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles

from ...audit import AuditLog
from ...audit import note as audit_note
from ...config import SYSTEMS_APP, Settings
from ...db import Database
from ...repository import Session
from ...ui.kit import (
    datetime_formatter,
    install_error_page,
    install_security,
    make_templates,
    page_context,
    sees,
)
from ..alerts import Announce
from ..client import Transport
from ..config import SEVERITY_TITLES
from ..repository import VulnerabilityRepository
from ..sync import VulnerabilitySync
from . import findings, hosts, overview, plugins, runs
from .common import _FLASH, _MAX_BODY_BYTES, _PACKAGE_DIR, PREFIX, SEVERITIES, TABS, logger
from .context import VulnerabilitiesContext


def create_app(
    settings: Settings,
    database: Database,
    *,
    audit: AuditLog | None = None,
    transport: Transport | None = None,
    task_backlinks: Callable[..., object] | None = None,
    announce: Announce | None = None,
) -> FastAPI:
    """``announce`` (seit 3.72.0) stellt den Alarm „neuer kritischer Fund“ zu; ``web/apps.py``
    gibt es mit, wenn es die persönlichen Benachrichtigungen gibt."""
    config = settings.vulnerabilities
    repository = VulnerabilityRepository(database)
    sync = VulnerabilitySync(
        database,
        config,
        timezone=settings.display_timezone,
        transport=transport,
        announce=announce,
    )
    app = FastAPI(title="Schwachstellen", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.repository = repository
    app.state.sync = sync
    # Eine geänderte Regelliste gilt sofort für den gespeicherten Bestand.
    try:
        repository.reclassify(config.auto_patterns)
    except Exception as exc:  # z. B. vor der Migration beim allerersten Start
        logger.info("Regelliste noch nicht angewendet (%s)", type(exc).__name__)

    templates = make_templates(
        _PACKAGE_DIR,
        PREFIX,
        settings.display_timezone,
        database=database,
        task_backlinks=task_backlinks,
    )
    local_datetime = datetime_formatter(settings.display_timezone)
    templates.env.globals["severity_titles"] = SEVERITY_TITLES
    templates.env.globals["severities"] = SEVERITIES
    templates.env.globals["tabs"] = TABS
    templates.env.globals["systems_prefix"] = f"/{SYSTEMS_APP}"
    templates.env.filters["day"] = lambda value: (
        value.astimezone(settings.display_timezone).strftime("%d.%m.%Y") if value else ""
    )
    app.mount("/static", StaticFiles(directory=_PACKAGE_DIR / "static"), name="static")
    install_security(app, PREFIX, _MAX_BODY_BYTES)

    def render(
        request: Request, name: str, session: Session, *, status_code: int = 200, **context: object
    ) -> Response:
        return templates.TemplateResponse(
            request,
            name,
            {
                **page_context(request, session, _FLASH),
                "systems_link": sees(request, SYSTEMS_APP),
                "configured": config.enabled,
                "last_success": repository.last_success(),
                **context,
            },
            status_code=status_code,
        )

    install_error_page(app, templates)

    def note(request: Request, session: Session, action: str, target: str, outcome: str) -> None:
        logger.info("%s: %s von %s (%s)", action, target, session.user.username, outcome)
        audit_note(request, audit, session.user.username, action, target=target, outcome=outcome)

    ctx = VulnerabilitiesContext(
        config=config,
        repository=repository,
        sync=sync,
        render=render,
        note=note,
        local_datetime=local_datetime,
    )
    # Feste Pfade vor den Pfaden mit Nummer, in jedem Bereich.
    app.include_router(overview.create_router(ctx))
    app.include_router(findings.create_router(ctx))
    app.include_router(hosts.create_router(ctx))
    app.include_router(plugins.create_router(ctx))
    app.include_router(runs.create_router(ctx))
    return app
