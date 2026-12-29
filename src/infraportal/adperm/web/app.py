"""Oberfläche der AD-Berechtigungen: Dienste, Vorlagen, gemeinsame Helfer und die Router."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import FormData
from starlette.exceptions import HTTPException as StarletteHTTPException

from ...audit import AuditLog
from ...config import Settings
from ...db import Database
from ...integrations.ldap.directory import Directory, LdapDirectory
from ...repository import Session
from ...security import tokens_equal
from ...suggestions import SuggestionStore
from ...ui.kit import form_str as _form_str
from ...ui.kit import install_error_page, install_security, make_templates, page_context
from ..admin import AdAdmin
from ..orders import OrderService
from ..repository import AdRepository
from ..verify import OrderCheck
from . import order, order_list
from .common import _FLASH, _MAX_BODY_BYTES, _PACKAGE_DIR, PREFIX
from .context import AdpermContext


def create_app(
    settings: Settings,
    database: Database,
    *,
    ad_account: Callable[[int], str],
    directory: Directory | None = None,
    suggestion_store: SuggestionStore | None = None,
    audit: AuditLog | None = None,
    task_backlinks: Callable[..., object] | None = None,
) -> FastAPI:
    """``ad_account`` liefert den AD-Kontonamen eines Portal-Benutzers (StartUser).
    ``task_backlinks`` liefert „Aufgaben, die hierauf verweisen“ zur gewählten Gruppe
    (``tasklinks.Backlinks``); ohne die Anwendung Aufgaben fehlt der Abschnitt."""
    ad = settings.ad
    repository = AdRepository(database)
    service = OrderService(
        directory or LdapDirectory(ad), repository, ad, settings.display_timezone
    )
    app = FastAPI(title="AD-Berechtigungen", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.repository = repository
    app.state.service = service
    # Hintergrundlauf für die Rückmeldung zu Aufträgen (web/lifespan.py); None = ausgeschaltet.
    app.state.order_check = (
        OrderCheck(service.directory, repository, database, ad.order_late_hours)
        if ad.configured and ad.order_late_hours
        else None
    )
    # Verwaltung (Mandanten, Gruppen, Import) liegt seit 1.12.0 unter /admin/adperm im Portal.
    app.state.admin = AdAdmin(repository, service, suggestion_store)

    # Eigene Vorlagen zuerst, dann die des Portals (gemeinsame Leiste _portalbar.html).
    templates = make_templates(
        _PACKAGE_DIR,
        PREFIX,
        settings.display_timezone,
        database=database,
        task_backlinks=task_backlinks,
    )

    templates.env.globals["ad_configured"] = ad.configured
    app.mount("/static", StaticFiles(directory=_PACKAGE_DIR / "static"), name="static")

    install_security(app, PREFIX, _MAX_BODY_BYTES)

    def render(
        request: Request, name: str, session: Session, *, status_code: int = 200, **context: object
    ) -> Response:
        return templates.TemplateResponse(
            request,
            name,
            {**page_context(request, session, _FLASH), **context},
            status_code=status_code,
        )

    install_error_page(app, templates)

    @asynccontextmanager
    async def read_form(
        request: Request, session: Session, *, max_files: int = 0
    ) -> AsyncIterator[FormData]:
        async with request.form(
            max_files=max_files, max_fields=16, max_part_size=_MAX_BODY_BYTES
        ) as form:
            if not tokens_equal(_form_str(form.get("csrf_token")), session.csrf_token):
                raise StarletteHTTPException(status_code=403)
            yield form

    def redirect(path: str) -> RedirectResponse:
        return RedirectResponse(PREFIX + path, status_code=303)

    ctx = AdpermContext(
        ad=ad,
        database=database,
        repository=repository,
        service=service,
        render=render,
        read_form=read_form,
        ad_account=ad_account,
        audit=audit,
    )
    # Auftrag, dann die Liste der Aufträge.
    app.include_router(order.create_router(ctx))
    app.include_router(order_list.create_router(ctx))
    return app
