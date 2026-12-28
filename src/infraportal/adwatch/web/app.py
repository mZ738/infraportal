"""AD-Gruppen-Wächter: Wer kam zu einer beobachteten Gruppe dazu, wer fiel weg (seit 3.25.0).

Nur lesend gegenüber dem AD. Beobachtet werden die Gruppen
aus der Liste in der Verwaltung; Namen sieht nur die Rolle „Benutzer“, „Nur-Lesen“ sieht
Zahlen; eine Änderung meldet das Monitoring als Warnung ohne Namen.
"""

from __future__ import annotations

from collections.abc import Callable

from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles

from ...alertnotes import AlertNotes
from ...audit import AuditLog
from ...audit import note as audit_note
from ...config import Settings
from ...db import Database
from ...repository import Session
from ...suggestions import team_choices_for
from ...ui.kit import install_error_page, install_security, make_templates
from ..repository import WatchRepository
from ..sync import WatchDirectory, WatchSync
from . import groups
from .common import _MAX_BODY_BYTES, _PACKAGE_DIR, PREFIX
from .context import AdwatchContext


def create_app(
    settings: Settings,
    database: Database,
    *,
    directory: WatchDirectory | None = None,
    audit: AuditLog | None = None,
    alert_notes: AlertNotes | None = None,
    task_backlinks: Callable[..., object] | None = None,
) -> FastAPI:
    """``task_backlinks`` liefert „Aufgaben, die hierauf verweisen“ für die Seite einer
    Gruppe (``tasklinks.Backlinks``); ohne die Anwendung Aufgaben fehlt der Abschnitt."""
    config = settings.adwatch
    repository = WatchRepository(database)
    configured = directory is not None
    sync = WatchSync(directory, repository, config, database) if directory is not None else None
    app = FastAPI(title="AD-Gruppen-Wächter", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.repository = repository
    app.state.sync = sync

    templates = make_templates(
        _PACKAGE_DIR,
        PREFIX,
        settings.display_timezone,
        database=database,
        team_choices=team_choices_for(database, settings.enabled_apps),
        task_backlinks=task_backlinks,
    )
    templates.env.globals["configured"] = configured
    templates.env.globals["has_groups"] = bool(config.groups)
    app.mount("/static", StaticFiles(directory=_PACKAGE_DIR / "static"), name="static")
    install_security(app, PREFIX, _MAX_BODY_BYTES)
    install_error_page(app, templates)

    def log(request: Request, session: Session, action: str, target: str) -> None:
        audit_note(request, audit, session.user.username, action, target=target)

    ctx = AdwatchContext(
        settings=settings,
        database=database,
        config=config,
        repository=repository,
        sync=sync,
        templates=templates,
        log=log,
        alert_notes=alert_notes,
    )
    app.include_router(groups.create_router(ctx))
    return app
