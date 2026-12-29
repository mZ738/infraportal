"""Software: Dienste, Vorlagen, gemeinsame Helfer und die Router."""

from __future__ import annotations

from collections.abc import Callable
from functools import partial

from fastapi import FastAPI, Request
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from ... import bulkedit
from ...audit import AuditLog
from ...audit import note as audit_note
from ...config import SYSTEMS_APP, Settings
from ...db import Database, latest_schema_version
from ...followups import Followups
from ...repository import Session
from ...suggestions import team_choices_for
from ...systems.inventory import InventoryService
from ...systems.models import SystemRecord
from ...systems.repositories import SystemRepository
from ...ui.kit import (
    datetime_formatter,
    install_error_page,
    install_security,
    make_templates,
    page_context,
    sees,
)
from .. import required
from ..certdeploy import KIND_CERT, KIND_CERT_TITLE, CertificateRollout
from ..clientscan import KIND_SCAN, KIND_SCAN_TITLE, ClientScan
from ..deploy import DEFAULT_ARGS, MAX_ARGS, Installer
from ..installer import KIND_TITLES
from ..maintenance import Maintenance
from ..patchdeploy import KIND_TITLE, KIND_UPDATE, PatchInstaller
from ..repository import Product, SoftwareRepository
from ..scanner import Scanner
from . import bulk, certs, install, lists, patches, products, scan
from . import required as required_web
from .common import _FLASH, _MAX_BODY_BYTES, _PACKAGE_DIR, PREFIX, logger
from .context import SoftwareContext

_STARTED: set[str] = set()
"""Datenbanken, deren unterbrochene Aufträge in diesem Prozess schon bereinigt sind."""


def create_app(
    settings: Settings,
    database: Database,
    *,
    audit: AuditLog | None = None,
    task_backlinks: Callable[..., object] | None = None,
    followups: Followups | None = None,
    maintenance: Maintenance | None = None,
) -> FastAPI:
    repository = SoftwareRepository(database)
    scanner = Scanner(database, settings.software)
    app = FastAPI(title="Software", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.repository = repository
    app.state.scanner = scanner
    system_repository = SystemRepository(database)

    def requery(system_id: int) -> object:
        """Den Server nach einer Installation neu abfragen, wenn das Portal selbst abfragt."""
        if not settings.inventory.enabled:
            return None
        service = InventoryService(
            database, settings.inventory, history_days=settings.systems_history_days
        )
        return service.check_one(system_id)

    installer = Installer(
        database,
        settings.software,
        settings.inventory,
        audit=audit,
        requery=requery,
        maintenance=maintenance if settings.software.auto_maintenance else None,
    )
    # Was ein Neustart des Portals unterbrochen hat, bleibt nicht als „läuft“ stehen. Nur beim
    # ersten Aufbau im Prozess: Das Speichern einer Einstellung baut die Anwendung neu, der
    # Thread einer laufenden Installation lebt dabei weiter. Bis 2.6.3 standen deren Aufträge
    # danach auf „fehlgeschlagen“, und die Sperre „eine Installation je Server“ war weg.
    key = str(settings.database_path)
    if key not in _STARTED and database.schema_version() == latest_schema_version():
        _STARTED.add(key)
        installer.jobs.abandon_running()
    app.state.installer = installer

    def install_targets() -> list[SystemRecord]:
        return [
            system
            for system in system_repository.list_systems()
            if system.has_report and system.os_family == "windows"
        ]

    team_choices = team_choices_for(database, settings.enabled_apps)
    templates = make_templates(
        _PACKAGE_DIR,
        PREFIX,
        settings.display_timezone,
        database=database,
        team_choices=team_choices,
        task_backlinks=task_backlinks,
    )
    local_datetime = datetime_formatter(settings.display_timezone)

    def size_text(value: int) -> str:
        return f"{value / 1024 / 1024:.1f} MB".replace(".", ",")

    templates.env.filters["size"] = size_text
    templates.env.globals["kind_titles"] = {
        **KIND_TITLES,
        KIND_UPDATE: KIND_TITLE,
        KIND_SCAN: KIND_SCAN_TITLE,
        KIND_CERT: KIND_CERT_TITLE,
    }
    templates.env.globals["kind_update"] = KIND_UPDATE
    templates.env.globals["kind_scan"] = KIND_SCAN
    templates.env.globals["kind_cert"] = KIND_CERT
    templates.env.globals["default_install_args"] = DEFAULT_ARGS
    templates.env.globals["max_install_args"] = MAX_ARGS
    templates.env.globals["auto_maintenance"] = installer.maintenance is not None
    templates.env.globals["systems_prefix"] = f"/{SYSTEMS_APP}"
    # Sammelbearbeitung der Produktliste (seit 3.46.0).
    templates.env.globals["bulk_fields"] = bulk.fields(team_choices)
    templates.env.globals["bulk_modes"] = bulkedit.MODES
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
                "systems_link": sees(request, SYSTEMS_APP),
                **context,
            },
            status_code=status_code,
        )

    install_error_page(app, templates)

    def note(
        request: Request, session: Session, action: str, target: str, outcome: str = "ok"
    ) -> None:
        logger.info("%s: %s von %s (%s)", action, target, session.user.username, outcome)
        audit_note(request, audit, session.user.username, action, target=target, outcome=outcome)

    def load(product_id: int) -> Product:
        product = repository.get_product(product_id)
        if product is None:
            raise StarletteHTTPException(status_code=404)
        return product

    ctx = SoftwareContext(
        settings=settings,
        repository=repository,
        scanner=scanner,
        render=render,
        note=note,
        load=load,
        local_datetime=local_datetime,
        installer=installer,
        install_targets=install_targets,
        environments=system_repository.environments,
        patch_installer=PatchInstaller(installer),
        systems=system_repository,
        client_scan=ClientScan(
            installer,
            settings.software.sccm_rescan_minutes,
            requery=settings.inventory.enabled,
        ),
        certificate_rollout=CertificateRollout(installer),
        followups=followups,
        server_facts=partial(required.server_facts, database),
    )
    app.state.client_scan = ctx.client_scan
    # Reihenfolge der Router = Reihenfolge der Routen, wie vor der Aufteilung (2.0.0).
    app.include_router(bulk.create_router(ctx, team_choices))
    app.include_router(lists.create_router(ctx))
    app.include_router(required_web.create_router(ctx))
    app.include_router(products.create_router(ctx))
    app.include_router(install.create_router(ctx))
    app.include_router(patches.create_router(ctx))
    app.include_router(scan.create_router(ctx))
    app.include_router(certs.create_router(ctx))
    return app
