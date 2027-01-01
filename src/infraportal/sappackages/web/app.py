"""SAP Package Bereitstellung: Oberfläche (seit 4.1.0)."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable

from fastapi import FastAPI, Request
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles

from ...audit import AuditLog
from ...audit import note as audit_note
from ...config import TASKS_APP, Settings
from ...db import Database, utc_now
from ...repository import Session
from ...tasklinks import TASKS_PREFIX, Ref, RefNames, Resolved
from ...ui.kit import install_error_page, install_security, make_templates, page_context, sees
from ..models import NO_SYSTEM, STATUS_TITLES
from ..repository import PackageRepository
from . import copy, items, lists, reset, systems
from .common import _FLASH, _MAX_BODY_BYTES, _PACKAGE_DIR, PREFIX, list_url, system_title
from .context import WebContext

logger = logging.getLogger("infraportal.sappackages.web")


def create_app(
    settings: Settings,
    database: Database,
    *,
    audit: AuditLog | None = None,
    tenant_choices: Callable[[], list[str]] | None = None,
    system_choices: Callable[[], list[str]] | None = None,
    ticket_url: Callable[[int], str] | None = None,
    task_backlinks: Callable[..., object] | None = None,
) -> FastAPI:
    """``task_backlinks`` liefert „Aufgaben, die hierauf verweisen“ für das Formular eines
    Punkts (``tasklinks.Backlinks``); ohne die Anwendung Aufgaben fehlt der Abschnitt."""
    repository = PackageRepository(database)
    zone = settings.display_timezone
    tenants_of = tenant_choices or (lambda: [])
    systems_of = system_choices or (lambda: [])
    app = FastAPI(
        title="SAP Package Bereitstellung", docs_url=None, redoc_url=None, openapi_url=None
    )
    app.state.repository = repository

    templates = make_templates(
        _PACKAGE_DIR, PREFIX, zone, database=database, task_backlinks=task_backlinks
    )
    templates.env.globals.update(
        status_titles=STATUS_TITLES,
        tenant_choices=tenants_of,
        system_choices=systems_of,
        list_url=list_url,
        system_title=system_title,
        NO_SYSTEM=NO_SYSTEM,
    )
    templates.env.filters["day"] = lambda value: value.strftime("%d.%m.%Y") if value else "—"
    app.mount("/static", StaticFiles(directory=_PACKAGE_DIR / "static"), name="static")
    install_security(app, PREFIX, _MAX_BODY_BYTES)

    def render(
        request: Request,
        name: str,
        session: Session | None,
        *,
        status_code: int = 200,
        **context: object,
    ) -> Response:
        return templates.TemplateResponse(
            request,
            name,
            {
                **page_context(request, session, _FLASH),
                "today": utc_now().astimezone(zone).date(),
                "tasks_link": sees(request, TASKS_APP),
                "lists": repository.lists(),
                **context,
            },
            status_code=status_code,
        )

    install_error_page(app, templates)

    def note(request: Request, session: Session, action: str, target: str = "") -> None:
        logger.info("%s: %s von %s", action, target, session.user.username)
        audit_note(request, audit, session.user.username, action, target=target)

    def tasks_of(request: Request, ids: Iterable[int]) -> dict[int, Resolved]:
        names = RefNames(database, lambda app_id: sees(request, app_id))
        found = names.lookup(Ref(TASKS_PREFIX, number) for number in ids)
        return {ref.id: resolved for ref, resolved in found.items() if ref.prefix == TASKS_PREFIX}

    ctx = WebContext(
        database=database,
        repository=repository,
        render=render,
        note=note,
        tenant_choices=tenants_of,
        system_choices=systems_of,
        ticket_url=ticket_url or (lambda number: ""),
        tasks_of=tasks_of,
    )
    app.include_router(reset.create_router(ctx))  # „/reset“ vor „/{item_id}“
    app.include_router(copy.create_router(ctx))  # „/copy“ ebenso
    app.include_router(systems.create_router(ctx))  # „/systems“ ebenso
    app.include_router(lists.create_router(ctx))  # „/lists“ ebenso
    app.include_router(items.create_router(ctx))
    return app
