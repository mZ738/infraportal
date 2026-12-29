"""SAP: Oberfläche (seit 3.13.0); ``create_app`` baut sie aus den Bereichen zusammen.

- ``overview``  Übersicht der Systeme, CSV-Export
- ``systems``   Seite eines Systems, Bearbeiten, Entfernen
- ``alerts``    offene Meldungen
- ``daily``     Tagescheck, als Seite und als CSV
- ``reports``   eingegangene Berichte
- ``software``  Softwarestand der Systeme im Vergleich, als Seite und als CSV
"""

from __future__ import annotations

from collections.abc import Callable

from fastapi import FastAPI, Request
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from ...audit import AuditLog
from ...config import SYSTEMS_APP, Settings
from ...db import Database, utc_now
from ...followups import Followups
from ...repository import Session
from ...suggestions import team_choices_for
from ...ui.kit import (
    datetime_formatter,
    install_error_page,
    install_security,
    make_templates,
    page_context,
    sees,
)
from ..models import LEVEL_TITLES, RATING_TITLES
from ..repository import SapRepository
from . import alerts, daily, overview, reports, software, systems
from .common import _FLASH, _MAX_BODY_BYTES, _PACKAGE_DIR, _SID, PREFIX, ServerRefs, match_servers
from .context import SapContext


def create_app(
    settings: Settings,
    database: Database,
    *,
    audit: AuditLog | None = None,
    server_refs: ServerRefs | None = None,
    task_backlinks: Callable[..., object] | None = None,
    followups: Followups | None = None,
) -> FastAPI:
    config = settings.sap
    repository = SapRepository(database, zone=settings.display_timezone)
    app = FastAPI(title="SAP", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.repository = repository

    templates = make_templates(
        _PACKAGE_DIR,
        PREFIX,
        settings.display_timezone,
        database=database,
        team_choices=team_choices_for(database, settings.enabled_apps),
        task_backlinks=task_backlinks,
    )
    local_datetime = datetime_formatter(settings.display_timezone)
    templates.env.globals["level_titles"] = LEVEL_TITLES
    templates.env.globals["rating_titles"] = RATING_TITLES
    templates.env.globals["systems_prefix"] = f"/{SYSTEMS_APP}"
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
                "now": utc_now(),
                "rules": config,
                "interval": config.interval_minutes,
                **context,
            },
            status_code=status_code,
        )

    install_error_page(app, templates)

    def servers(request: Request, hosts: set[str]) -> dict[str, int]:
        if server_refs is None or not sees(request, SYSTEMS_APP):
            return {}
        return match_servers(hosts, server_refs())

    def known(sid: str) -> str:
        if not _SID.fullmatch(sid):
            raise StarletteHTTPException(status_code=404)
        return sid

    ctx = SapContext(
        config=config,
        repository=repository,
        audit=audit,
        followups=followups,
        render=render,
        local_datetime=local_datetime,
        servers=servers,
        known=known,
    )
    # Reihenfolge der Router = Reihenfolge der Routen (/systems.csv vor /systems/{sid}).
    app.include_router(overview.create_router(ctx))
    app.include_router(systems.create_router(ctx))
    app.include_router(alerts.create_router(ctx))
    app.include_router(daily.create_router(ctx))
    app.include_router(reports.create_router(ctx))
    app.include_router(software.create_router(ctx))
    return app
