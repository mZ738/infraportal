"""Modul Zertifikatsinventar: Middleware, Fehlerseiten, Router."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import datetime
from urllib.parse import urlencode

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import FormData
from starlette.exceptions import HTTPException as StarletteHTTPException

from ... import bulkedit
from ...apitokens import has_tokens
from ...audit import AuditLog
from ...audit import note as audit_note
from ...config import CERTIFICATES_APP, FIREWALL_APP, SOFTWARE_APP, Settings
from ...crosslinks import ServerRef
from ...db import Database, utc_now
from ...followups import Followups
from ...integrations.azuredevops.client import WorkItemClient
from ...repository import Session
from ...security import tokens_equal
from ...suggestions import SuggestionStore
from ...systems.repositories import SystemRepository
from ...systems.web.server_form_return import BACK_CERTIFICATES
from ...ui.kit import (
    install_error_page,
    install_security,
    make_templates,
    may_write_in,
    page_context,
    sees,
)
from ..config import CertificatesSettings
from ..monitoring import MonitorService, run_monitor_scheduler
from ..notify import days_expired, days_remaining
from ..repository import RENEWAL_LABELS, RENEWALS, CertificateRecord, Repository
from ..server_csr import ServerCsr
from ..tickets import build_service, run_ticket_scheduler
from ..weakness import find_weaknesses, signed_by_itself
from . import bulk, certificates, scan, server_requests, uploads
from . import calendar as calendar_pages
from . import csr as csr_pages
from . import lifetimes as lifetime_pages
from . import monitoring as monitoring_pages
from . import tickets as ticket_pages
from .common import (
    _FLASH_MESSAGES,
    _FORM_OVERHEAD_BYTES,
    _PACKAGE_DIR,
    _form_str,
)
from .context import WebContext

logger = logging.getLogger(__name__)
PREFIX = f"/{CERTIFICATES_APP}"


def start_ticket_scheduler(
    settings: CertificatesSettings, app: FastAPI
) -> asyncio.Task[None] | None:
    """Startet die regelmäßige Ticket-Anlage, wenn Azure DevOps konfiguriert und sie an ist."""
    config = settings.tickets
    if not config.auto or app.state.tickets is None:
        return None
    logger.info(
        "Tickets für Zertifikate aktiv: Schwelle=%d Tage, Intervall=%d min",
        config.threshold_days,
        config.interval_minutes,
    )
    return asyncio.create_task(run_ticket_scheduler(app.state.tickets, config.interval_minutes))


def start_monitor_scheduler(
    settings: CertificatesSettings, app: FastAPI
) -> asyncio.Task[None] | None:
    """Startet die Überwachung der Adressen, wenn sie eingeschaltet ist."""
    config = settings.monitoring
    if not config.enabled:
        return None
    logger.info(
        "Überwachung aktiv: Abstand=%d h, Pause nach %d Tagen, zusätzliche Netze=%s",
        config.interval_hours,
        config.pause_after_days,
        ",".join(config.extra_networks) or "keine",
    )
    return asyncio.create_task(run_monitor_scheduler(app.state.monitor))


def create_app(
    core_settings: Settings,
    database: Database,
    suggestion_store: SuggestionStore,
    *,
    firewall_server: Callable[[str], dict[str, object] | None] | None = None,
    firewall_servers: Callable[[], list[ServerRef]] | None = None,
    system_fqdns: Callable[[], list[str]] | None = None,
    work_items: WorkItemClient | None = None,
    ticket_client: Callable[[int], WorkItemClient | None] = lambda user_id: None,
    has_pat: Callable[[int], bool] = lambda user_id: True,
    audit: AuditLog | None = None,
    server_form: str = "",
    task_backlinks: Callable[..., object] | None = None,
    followups: Followups | None = None,
) -> FastAPI:
    """``firewall_server`` liefert den gleichnamigen Server, sofern Firewall-Management aktiv.

    ``work_items`` ist die gemeinsame Anbindung an Azure DevOps, sofern konfiguriert;
    ``ticket_client`` liefert zu einer Benutzer-ID den Zugang dieser Person (seit 4.2.0) und
    verlangt ihr eigenes Zugriffstoken; ``has_pat`` sagt vorab, ob sie eines hat.
    """
    settings = core_settings.certificates
    repository = Repository(database)

    app = FastAPI(title="Zertifikatsinventar", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.repository = repository
    devops = core_settings.azure_devops
    tickets = build_service(repository, settings, devops, work_items)
    app.state.tickets = tickets
    app.state.settings = settings
    monitor = MonitorService(database, settings.monitoring, audit=audit)
    app.state.monitor = monitor

    # Eigene Vorlagen zuerst, dann die des Portals (gemeinsame Leiste _portalbar.html).
    templates = make_templates(
        _PACKAGE_DIR,
        PREFIX,
        settings.display_timezone,
        database=database,
        task_backlinks=task_backlinks,
    )
    env = templates.env
    env.globals["thresholds"] = settings.notify_thresholds_days

    def status_of(value: datetime) -> str:
        days = (value - utc_now()).total_seconds() / 86400
        if days <= 0:
            return "expired"
        if days <= 7:
            return "critical"
        if days <= max(settings.notify_thresholds_days):
            return "warning"
        return "ok"

    env.globals["status_of"] = status_of
    env.globals["days_remaining"] = lambda cert: days_remaining(cert, utc_now())
    env.globals["days_expired"] = lambda cert: days_expired(cert, utc_now())
    env.globals["days_until"] = lambda value: (value - utc_now()).days
    env.globals["findings_of"] = find_weaknesses
    env.globals["signed_by_itself"] = signed_by_itself
    env.globals["timezone_name"] = str(settings.display_timezone)
    env.globals["suggestion_lists"] = suggestion_store.for_forms
    env.globals["renewal_choices"] = [(value, RENEWAL_LABELS[value]) for value in RENEWALS]
    # Seit 2.5.0: Server legt man in Server / Systeme an (sonst im Firewall-Management).
    servers_app_title = (
        "Firewall-Management" if server_form == f"/{FIREWALL_APP}" else "Server / Systeme"
    )
    env.globals["servers_app_title"] = servers_app_title
    env.globals["server_form_url"] = (
        f"{server_form}/servers/new?back={BACK_CERTIFICATES}" if server_form else ""
    )
    systems = SystemRepository(database)
    env.globals["prefix"] = PREFIX

    def permalink(certificate_id: int) -> str:
        """Dauerhafter Link auf ein Zertifikat; absolut, wenn BASE_URL gesetzt ist."""
        path = f"/certificates/{certificate_id}"
        return (settings.base_url + path) if settings.base_url else PREFIX + path

    def firewall_url(system: str) -> str:
        """Querverweis ins Firewall-Management: dort direkt zum Server mit diesem Namen."""
        return f"/{FIREWALL_APP}/servers/lookup?" + urlencode({"name": system})

    env.globals["permalink"] = permalink
    env.globals["tickets_enabled"] = tickets is not None
    env.globals["needs_pat"] = lambda user: tickets is not None and not has_pat(user.id)
    env.globals["ticket_url"] = None
    if tickets and devops and settings.tickets.project:
        client, project = devops, settings.tickets.project

        def ticket_url(work_item_id: int) -> str:
            return client.work_item_url(project, work_item_id)

        env.globals["ticket_url"] = ticket_url
    # Seit 4.0.0 je Aufruf gefragt: Tokens legt ein Admin im laufenden Portal an.
    env.globals["api_enabled"] = lambda: has_tokens(database)
    env.globals["firewall_url"] = firewall_url if firewall_server else None
    env.globals["monitoring_enabled"] = settings.monitoring.enabled
    # Sammelbearbeitung der Übersicht (seit 3.46.0).
    env.globals["bulk_fields"] = bulk.fields(lambda key: suggestion_store.for_forms().get(key, []))
    env.globals["bulk_modes"] = bulkedit.MODES

    app.mount("/static", StaticFiles(directory=_PACKAGE_DIR / "static"), name="static")

    install_security(app, PREFIX, settings.max_upload_bytes + _FORM_OVERHEAD_BYTES)

    def redirect(path: str) -> RedirectResponse:
        return RedirectResponse(PREFIX + path, status_code=303)

    install_error_page(app, templates)

    @asynccontextmanager
    async def read_form(
        request: Request,
        expected_csrf: str | None,
        *,
        max_files: int = 0,
        max_fields: int = 10,
        max_part_size: int = 64 * 1024,
    ) -> AsyncIterator[FormData]:
        """Liest das Formular, prüft das CSRF-Token und schließt hochgeladene Dateien sicher."""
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
        return templates.TemplateResponse(
            request,
            name,
            {
                **page_context(request, session, _FLASH_MESSAGES),
                # Querverweise nur, wenn der Benutzer die andere Anwendung sieht (seit 1.42.0).
                "sees_firewall": sees(request, FIREWALL_APP),
                "may_edit_servers": may_write_in(request, server_form.strip("/")),
                # Rollout auf Server läuft in „Software“ (seit 3.62.0).
                "rollout_link": sees(request, SOFTWARE_APP),
                **context,
            },
            status_code=status_code,
        )

    def load_certificate(certificate_id: int) -> CertificateRecord:
        cert = repository.get_certificate(certificate_id)
        if cert is None:
            raise StarletteHTTPException(status_code=404)
        return cert

    # Reihenfolge der Router = Reihenfolge der Routen (/certificates/new vor /certificates/{id}).
    def note(request: Request, session: Session, action: str, target: str = "") -> None:
        audit_note(request, audit, session.user.username, action, target=target)

    # Seit 3.68.0: certreq auf Windows-Servern, mit einem im Formular eingegebenen Konto.
    server_csr = ServerCsr(core_settings.inventory)
    app.state.server_csr = server_csr
    ctx = WebContext(
        note=note,
        audit=audit,
        settings=settings,
        repository=repository,
        suggestion_store=suggestion_store,
        templates=templates,
        firewall_server=firewall_server,
        firewall_servers=firewall_servers,
        system_fqdns=system_fqdns,
        redirect=redirect,
        read_form=read_form,
        render=render,
        load_certificate=load_certificate,
        tickets=tickets,
        ticket_client=ticket_client,
        has_pat=has_pat,
        monitor=monitor,
        dns_suffixes=core_settings.dns_search_suffixes,
        known_system=(
            (lambda name: systems.find_by_name(name) is not None) if server_form else None
        ),
        servers_app_title=servers_app_title,
        followups=followups,
        server_csr=server_csr,
    )
    app.include_router(uploads.create_router(ctx))
    app.include_router(ticket_pages.create_router(ctx))
    app.include_router(scan.create_router(ctx))
    app.include_router(calendar_pages.create_router(ctx))
    app.include_router(csr_pages.create_router(ctx))
    app.include_router(lifetime_pages.create_router(ctx))
    app.include_router(server_requests.create_router(ctx, server_csr))
    app.include_router(monitoring_pages.create_router(ctx))
    app.include_router(bulk.create_router(ctx))
    app.include_router(certificates.create_router(ctx))
    return app
