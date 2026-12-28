"""Lizenzen und Zugänge: Oberfläche (seit 3.41.0)."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import date

from fastapi import FastAPI, Request
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles

from ... import bulkedit
from ...audit import AuditLog
from ...audit import note as audit_note
from ...config import SYSTEMS_APP, Settings
from ...db import Database, utc_now
from ...followups import Followups
from ...integrations.azuredevops.config import AzureDevOpsConfig
from ...integrations.azuredevops.licensing import Transport
from ...repository import Session
from ...ui.kit import (
    install_error_page,
    install_security,
    make_templates,
    page_context,
    sees,
)
from ..ad import SearcherFactory
from ..evaluate import LEVEL_TITLES, Evaluation, evaluate
from ..models import CREDENTIAL_KINDS, FETCH_TITLES, LICENSE_KINDS, SOURCES
from ..repository import LicenseRepository
from ..sync import LicenseSync
from . import bulk, credentials, fetches, licenses, overview, pools
from .common import _FLASH, _MAX_BODY_BYTES, _PACKAGE_DIR, LEVEL_FILTERS, PREFIX
from .context import WebContext

logger = logging.getLogger("infraportal.licenses.web")


def create_app(
    settings: Settings,
    database: Database,
    *,
    audit: AuditLog | None = None,
    searchers: SearcherFactory | None = None,
    azure_devops: AzureDevOpsConfig | None = None,
    transport: Transport | None = None,
    connections: tuple[tuple[str, str], ...] = (),
    home_domains: tuple[str, ...] = (),
    team_choices: Callable[[], list[str]] | None = None,
    tenant_choices: Callable[[], list[str]] | None = None,
    task_backlinks: Callable[..., object] | None = None,
    followups: Followups | None = None,
) -> FastAPI:
    """``followups`` zeigt vor dem Löschen, was auf eine Lizenz, einen Pool oder einen Zugang
    verweist, und legt danach die Aufgaben an (seit 3.65.0)."""
    config = settings.licenses
    zone = settings.display_timezone
    repository = LicenseRepository(database)
    adopted = repository.adopt_automic_token()  # einmalig beim Update auf 3.41.1
    if adopted:
        logger.info("Lizenzen und Zugänge: Token der Automic-Anbindung übernommen (%s)", adopted)
    sync = LicenseSync(
        database,
        config,
        timezone=zone,
        searchers=searchers,
        azure_devops=azure_devops,
        transport=transport,
        connections=connections,
        home_domains=home_domains,
    )
    app = FastAPI(title="Lizenzen und Zugänge", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.repository = repository
    app.state.sync = sync
    app.state.audit = audit  # für die Meldungen per API (licenses/api.py, seit 3.42.0)

    def today() -> date:
        return utc_now().astimezone(zone).date()

    def current() -> Evaluation:
        return evaluate(repository, config, today())

    app.state.evaluate = current

    templates = make_templates(
        _PACKAGE_DIR, PREFIX, zone, database=database, task_backlinks=task_backlinks
    )
    templates.env.globals.update(
        level_titles=LEVEL_TITLES,
        license_kinds=LICENSE_KINDS,
        credential_kinds=CREDENTIAL_KINDS,
        sources=SOURCES,
        fetch_titles=FETCH_TITLES,
        level_filters=LEVEL_FILTERS,
        defaults=(config.warn_days, config.critical_days),
        usage_percent=config.usage_warn_percent,
        # Seit 3.44.0: Vorschläge für das Sachgebiet (gemeinsame Vorschlagsliste).
        team_choices=team_choices or (lambda: []),
        # Seit 3.46.0: Vorschläge für den Mandanten einer Lizenz.
        tenant_choices=tenant_choices or (lambda: []),
    )
    templates.env.filters["day"] = lambda value: value.strftime("%d.%m.%Y") if value else "—"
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
                "sources_ready": sync.configured,
                # Links auf die Server nur, wenn der Benutzer „Server / Systeme“ sieht.
                "systems_link": sees(request, SYSTEMS_APP),
                **context,
            },
            status_code=status_code,
        )

    install_error_page(app, templates)

    def note(request: Request, session: Session, action: str, target: str, outcome: str) -> None:
        logger.info("%s: %s von %s (%s)", action, target, session.user.username, outcome)
        audit_note(request, audit, session.user.username, action, target=target, outcome=outcome)

    ctx = WebContext(
        config=config,
        zone=zone,
        database=database,
        repository=repository,
        sync=sync,
        current=current,
        render=render,
        note=note,
        team_choices=team_choices or (lambda: []),
        tenant_choices=tenant_choices or (lambda: []),
        followups=followups,
    )

    # Seit 3.46.0 vor den übrigen: „/licenses/bulk“ sonst als „/licenses/{license_id}“.
    bulk_router, bulk_fields_of = bulk.create_router(ctx)
    templates.env.globals.update(bulk_fields_of=bulk_fields_of, bulk_modes=bulkedit.MODES)
    app.include_router(bulk_router)
    for module in (overview, licenses, credentials, fetches, pools):
        app.include_router(module.create_router(ctx))
    return app
