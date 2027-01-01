"""Tickets: Aufgaben in Azure DevOps unter einer gewählten User Story anlegen (seit 3.15.0)."""

from __future__ import annotations

from collections.abc import Callable

from fastapi import FastAPI, Request
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles

from ...audit import AuditLog
from ...config import Settings
from ...db import Database, latest_schema_version, utc_now
from ...repository import Session
from ...tasklinks import TicketFactsReader
from ...ui.kit import (
    can_write,
    install_error_page,
    install_security,
    make_templates,
    page_context,
)
from ..epics import EpicRepository
from ..form import People
from ..formtemplates import TemplateRepository
from ..images import MAX_IMAGE_BYTES, MAX_IMAGES, MAX_IMAGES_BYTES
from ..imports import Importer, ImportRepository
from ..repository import TicketRepository
from ..tree import TicketClient, TreeCache
from . import check, create, special, tree
from . import templates as form_templates
from .common import (
    _FLASH,
    _MAX_BODY_BYTES,
    _PACKAGE_DIR,
    PREFIX,
    TaskTicketed,
    TaskTitle,
    Teams,
    Tenants,
)
from .context import TicketsContext

_STARTED: set[str] = set()
"""Datenbanken, deren unterbrochene Importe in diesem Prozess schon bereinigt sind."""


def create_app(
    settings: Settings,
    database: Database,
    *,
    client: TicketClient | None = None,
    tenants: Tenants | None = None,
    teams: Teams | None = None,
    audit: AuditLog | None = None,
    task_title: TaskTitle | None = None,
    task_ticketed: TaskTicketed | None = None,
    people: People | None = None,
    ticket_client: Callable[[int], TicketClient | None] | None = None,
    ticket_writer: Callable[[int], TicketClient | None] | None = None,
    has_pat: Callable[[int], bool] | None = None,
    pat_notice: Callable[[int], str] | None = None,
    ticket_facts: TicketFactsReader | None = None,
) -> FastAPI:
    """``task_title`` und ``task_ticketed`` verbinden die Anwendung mit der Anwendung Aufgaben
    (seit 3.47.0, „Ticket aus einer Aufgabe“); ohne sie gibt es die Herkunft ``?task=`` nicht.
    ``people``: wer unter „Zugewiesen an“ wählbar ist (seit 3.58.0, form.assignee).
    ``ticket_client`` und ``has_pat``: Zugang einer Person zum Lesen, und ob sie ein eigenes
    Zugriffstoken hat (seit 4.2.0); ``ticket_writer``: ihr Zugang zum Anlegen, nur mit eigenem
    Token; ``pat_notice``: Hinweis, wenn es bald abläuft (seit 4.3.0).
    ``ticket_facts``: Status und Zuweisung der angelegten Tickets für die Seite „Angelegt“."""
    config = settings.tickets
    devops = settings.azure_devops
    repository = TicketRepository(database)
    cache = TreeCache(client, config) if client is not None else None
    configured = client is not None and devops is not None
    app = FastAPI(title="Tickets", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.repository = repository
    app.state.cache = cache

    templates = make_templates(_PACKAGE_DIR, PREFIX, settings.display_timezone, database=database)
    templates.env.globals["configured"] = configured
    templates.env.globals["has_epics"] = bool(config.epics)
    templates.env.globals["parent_types"] = " oder ".join(config.parent_types)
    # Seit 4.6.0: Grenzen der Bilder am Formular, für den Hinweis und für ticket.js.
    templates.env.globals["max_images"] = MAX_IMAGES
    templates.env.globals["max_image_bytes"] = MAX_IMAGE_BYTES
    templates.env.globals["max_images_bytes"] = MAX_IMAGES_BYTES
    app.mount("/static", StaticFiles(directory=_PACKAGE_DIR / "static"), name="static")
    install_security(app, PREFIX, _MAX_BODY_BYTES)

    def work_item_url(project: str, number: int) -> str:
        return devops.work_item_url(project, number) if devops is not None else ""

    templates.env.globals["work_item_url"] = work_item_url

    def render(
        request: Request, name: str, session: Session, *, status_code: int = 200, **context: object
    ) -> Response:
        return templates.TemplateResponse(
            request,
            name,
            {
                **page_context(request, session, _FLASH),
                "is_admin": session.user.is_admin,
                "pat_notice": pat_notice(session.user.id) if pat_notice is not None else "",
                "pat_missing": (
                    configured
                    and has_pat is not None
                    and can_write(request)
                    and not has_pat(session.user.id)
                ),
                **context,
            },
            status_code=status_code,
        )

    install_error_page(app, templates)

    ctx = TicketsContext(
        config=config,
        devops=devops,
        client=client,
        repository=repository,
        database=database,
        epics=EpicRepository(database),
        templates=TemplateRepository(database),
        cache=cache,
        render=render,
        work_item_url=work_item_url,
        today=lambda: utc_now().astimezone(settings.display_timezone).date(),
        audit=audit,
        tenants=tenants,
        teams=teams,
        people=people,
        task_title=task_title,
        task_ticketed=task_ticketed,
        ticket_client=ticket_client,
        ticket_writer=ticket_writer,
        ticket_facts=ticket_facts,
    )
    # Reihenfolge wie bisher: Auswahl und Neu lesen, Anlegen und Angelegt, Prüfung.
    app.include_router(tree.create_router(ctx))
    app.include_router(create.create_router(ctx))
    app.include_router(check.create_router(ctx))
    app.include_router(form_templates.create_router(ctx))
    imports = ImportRepository(database)
    # Nur beim ersten Aufbau im Prozess: Das Speichern einer Einstellung baut die Anwendung neu,
    # der Thread eines laufenden Imports lebt dabei weiter.
    key = str(settings.database_path)
    if key not in _STARTED and database.schema_version() == latest_schema_version():
        _STARTED.add(key)
        imports.abandon_running()
    app.state.imports = imports
    app.include_router(special.create_router(ctx, imports, Importer(imports, audit)))
    return app
