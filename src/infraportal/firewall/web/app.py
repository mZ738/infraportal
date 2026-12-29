"""Modul Firewall-Management: Middleware, Fehlerseiten, Router."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from urllib.parse import urlencode

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import FormData
from starlette.exceptions import HTTPException as StarletteHTTPException

from ... import bulkedit
from ...audit import AuditLog
from ...audit import note as audit_note
from ...config import CERTIFICATES_APP, FIREWALL_APP, SYSTEMS_APP, Settings
from ...db import Database
from ...devopstickets import REASON_PARAM, explain
from ...followups import Followups
from ...integrations.azuredevops.client import WorkItemClient
from ...repository import Session
from ...security import tokens_equal
from ...suggestions import SuggestionStore
from ...systems.repositories import SystemRepository
from ...systems.web.context import MonitorView
from ...ui.kit import (
    install_error_page,
    install_security,
    make_templates,
    may_write_in,
    page_context,
    sees,
)
from ..models import RuleRecord, ServerRecord, net_locked, nets_locked
from ..portcheck import PortCheckService
from ..repository import Repository
from ..reviews import ReviewStore
from ..tickets import RuleTicketService
from ..validation import Protocol, ServerRole, format_ports, is_address
from . import bulk, listing, matrix, ports, review, rules, rulestart, serverform, servers
from .common import (
    _FLASH_MESSAGES,
    _FORM_PART_BYTES,
    _MAX_BODY_BYTES,
    _PACKAGE_DIR,
    TICKET_FAILED,
    _form_str,
)
from .context import WebContext
from .returnto import here

logger = logging.getLogger(__name__)
PREFIX = f"/{FIREWALL_APP}"


def create_app(
    settings: Settings,
    database: Database,
    suggestion_store: SuggestionStore,
    *,
    certificate_count: Callable[[str], int] | None = None,
    work_items: WorkItemClient | None = None,
    ticket_client: Callable[[int], WorkItemClient | None] = lambda user_id: None,
    has_pat: Callable[[int], bool] = lambda user_id: True,
    monitor_views: Callable[[], Sequence[MonitorView]] | None = None,
    system_addresses: Callable[[str], list[tuple[str, str]]] | None = None,
    audit: AuditLog | None = None,
    server_form: str = "",
    task_backlinks: Callable[..., object] | None = None,
    followups: Followups | None = None,
) -> FastAPI:
    """``certificate_count`` zählt Zertifikate je Server, wenn das Inventar aktiv ist.

    ``work_items`` ist die gemeinsame Anbindung an Azure DevOps, sofern konfiguriert;
    ``ticket_client`` liefert zu einer Benutzer-ID den Zugang dieser Person (seit 4.2.0) und
    verlangt ihr eigenes Zugriffstoken; ``has_pat`` sagt vorab, ob sie eines hat.
    """
    repository = Repository(database)
    devops = settings.azure_devops
    ticket_settings = settings.firewall_tickets
    tickets = (
        RuleTicketService(
            repository,
            ticket_settings,
            devops,
            work_items,
            f"{settings.base_url}{PREFIX}" if settings.base_url else None,
            zone=settings.display_timezone,
        )
        if devops and work_items and ticket_settings.project
        else None
    )
    app = FastAPI(title="Firewall-Management", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.repository = repository
    app.state.tickets = tickets
    # Seit 3.68.0: Portprüfung von der Quelle aus, mit dem Konto der Inventarisierung; die
    # Quelle ist ein Server mit verknüpftem System, also nur mit Server / Systeme.
    port_check = (
        PortCheckService(
            database,
            repository,
            settings.inventory,
            nightly=settings.firewall_portcheck_nightly,
        )
        if settings.is_enabled(SYSTEMS_APP)
        else None
    )
    app.state.port_check = port_check
    reviews = ReviewStore(database, settings.firewall_review_months, settings.display_timezone)

    # Eigene Vorlagen zuerst, dann die des Portals (gemeinsame Leiste _portalbar.html).
    templates = make_templates(
        _PACKAGE_DIR,
        PREFIX,
        settings.display_timezone,
        database=database,
        task_backlinks=task_backlinks,
    )
    env = templates.env

    def permalink(server_id: int) -> str:
        """Dauerhafter Link auf einen Server; absolut, wenn BASE_URL gesetzt ist."""
        return (settings.base_url or "") + f"{PREFIX}/servers/{server_id}"

    def certificates_url(server_name: str) -> str:
        """Querverweis ins Zertifikatsinventar: Übersicht exakt gefiltert nach Server / System."""
        return f"/{CERTIFICATES_APP}/?{urlencode({'system': server_name})}"

    env.globals["timezone_name"] = str(settings.display_timezone)
    env.globals["needs_pat"] = lambda user: tickets is not None and not has_pat(user.id)
    env.globals["permalink"] = permalink
    env.globals["format_ports"] = format_ports
    env.globals["is_address"] = is_address
    env.globals["roles"] = list(ServerRole)
    env.globals["protocols"] = list(Protocol)
    env.globals["suggestion_lists"] = suggestion_store.for_forms
    env.globals["certificates_url"] = certificates_url if certificate_count else None
    env.globals["prefix"] = PREFIX
    env.globals["certificates_app"] = CERTIFICATES_APP
    env.globals["systems_app"] = SYSTEMS_APP
    # Ohne Server / Systeme pflegt diese Anwendung auch die Stammdaten der Server.
    env.globals["servers_here"] = not server_form
    env.globals["servers_app_title"] = "Server / Systeme" if server_form else "Firewall-Management"
    env.globals["port_check_enabled"] = port_check is not None

    env.globals["ticket_url"] = None
    if tickets and devops and ticket_settings.project:
        client, project = devops, ticket_settings.project

        def ticket_url(work_item_id: int) -> str:
            return client.work_item_url(project, work_item_id)

        env.globals["ticket_url"] = ticket_url

    app.mount("/static", StaticFiles(directory=_PACKAGE_DIR / "static"), name="static")

    install_security(app, PREFIX, _MAX_BODY_BYTES)

    def redirect(path: str) -> RedirectResponse:
        return RedirectResponse(PREFIX + path, status_code=303)

    install_error_page(app, templates)

    @asynccontextmanager
    async def read_form(
        request: Request,
        expected_csrf: str | None,
        *,
        max_files: int = 0,
        max_fields: int = 16,
        max_part_size: int = _FORM_PART_BYTES,
    ) -> AsyncIterator[FormData]:
        """Liest das Formular (ohne Dateien) und prüft das CSRF-Token."""
        async with request.form(
            max_files=max_files, max_fields=max_fields, max_part_size=max_part_size
        ) as form:
            if not tokens_equal(_form_str(form.get("csrf_token")), expected_csrf):
                raise StarletteHTTPException(status_code=403)
            yield form

    def render(
        request: Request,
        name: str,
        session: Session | None,
        *,
        status_code: int = 200,
        **context: object,
    ) -> Response:
        base = page_context(request, session, _FLASH_MESSAGES)
        if request.query_params.get("msg") in TICKET_FAILED:
            # Mit dem Grund aus Azure DevOps, den die Anlage gemerkt hat (devopstickets).
            base["flash"] = explain(
                _FLASH_MESSAGES[request.query_params["msg"]],
                session.user.id if session else None,
                request.query_params.get(REASON_PARAM, ""),
            )
        return templates.TemplateResponse(
            request,
            name,
            {
                **base,
                "here": here(request),
                # Querverweise nur, wenn der Benutzer die andere Anwendung sieht (seit 1.42.0).
                "sees_certificates": sees(request, CERTIFICATES_APP),
                "sees_systems": sees(request, SYSTEMS_APP),
                "may_edit_servers": may_write_in(
                    request, SYSTEMS_APP if server_form else FIREWALL_APP
                ),
                **context,
            },
            status_code=status_code,
        )

    def load_server(server_id: int) -> ServerRecord:
        server = repository.get_server(server_id)
        if server is None:
            raise StarletteHTTPException(status_code=404)
        return server

    def load_rule(server_id: int, rule_id: int) -> RuleRecord:
        rule = repository.get_rule(server_id, rule_id)
        if rule is None:
            raise StarletteHTTPException(status_code=404)
        return rule

    # Reihenfolge der Router = Reihenfolge der Routen (/servers/new vor /servers/{id}).
    def note(request: Request, session: Session, action: str, target: str = "") -> None:
        audit_note(request, audit, session.user.username, action, target=target)

    ctx = WebContext(
        note=note,
        audit=audit,
        settings=settings,
        repository=repository,
        suggestion_store=suggestion_store,
        templates=templates,
        certificate_count=certificate_count,
        redirect=redirect,
        read_form=read_form,
        render=render,
        load_server=load_server,
        load_rule=load_rule,
        tickets=tickets,
        ticket_client=ticket_client,
        has_pat=has_pat,
        monitor_views=monitor_views,
        system_addresses=system_addresses,
        server_form=server_form,
        followups=followups,
        port_check=port_check,
        reviews=reviews,
    )
    # Seit 3.46.0: Sammelbearbeitung, vor den übrigen Routen.
    app.include_router(bulk.create_router(ctx))
    templates.env.globals.update(bulk_fields=bulk.fields(ctx), bulk_modes=bulkedit.MODES)
    # Seit 4.7.0: Eingeschränkte lesen Client-Netze nur; die Vorlagen blenden Knöpfe aus.
    templates.env.globals.update(net_locked=net_locked, nets_locked=nets_locked)
    app.include_router(listing.create_router(ctx))
    if not server_form:
        # Ohne Server / Systeme bleibt das Formular hier (seit 2.5.0; serverform.py).
        app.include_router(
            serverform.create_router(
                settings=settings,
                database_repository=repository,
                systems=SystemRepository(database),
                suggestion_store=suggestion_store,
                render=render,
                read_form=read_form,
                note=note,
                place=serverform.FormPlace(
                    prefix=PREFIX,
                    saved_url=lambda server_id, _system, _back, message, hint: (
                        f"{PREFIX}/servers/{server_id}?msg={message}"
                        + (f"&dns={hint}" if hint else "")
                    ),
                    cancel_url=lambda server, _system, _back: (
                        f"{PREFIX}/servers/{server.id}" if server else f"{PREFIX}/"
                    ),
                ),
            )
        )
    if port_check is not None:
        app.include_router(ports.create_router(ctx, port_check))
    app.include_router(matrix.create_router(ctx))
    app.include_router(review.create_router(ctx, reviews))
    app.include_router(servers.create_router(ctx))
    app.include_router(rulestart.create_router(ctx))
    app.include_router(rules.create_router(ctx))
    return app
