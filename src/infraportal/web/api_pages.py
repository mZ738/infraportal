"""API für Skripte einhängen und die Übersicht ihrer Endpunkte."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from ..api import (
    API_PREFIX,
    create_api,
    describe_endpoints,
)
from ..apiformat import CODE_TEXTS
from ..apitokens import SCOPE_PORTAL, ApiTokenStore
from ..certificates.api import CertificateReader
from ..config import Settings
from ..db import Database, utc_now
from ..integrations.prometheus.exposition import Family
from ..monitoring.availability import AvailabilityRepository
from ..monitoring.external import ExternalProbes
from ..monitoring.generate import read_scrape_token
from ..monitoring.metrics import (
    AdGroupWatch,
    ExternalRows,
    VulnerabilityRows,
    collect,
)
from ..monitoring.metrics_extra import (
    MaturityRows,
    TicketRows,
    api_token_families,
    maturity_families,
    ticket_families,
)
from ..monitoring.sources import build_sources
from ..repository import Session
from ..suggestions import SuggestionStore
from ..systems.repositories import SystemRepository
from ..ui.kit import Render
from ..vulnerabilities.repository import STATE_FIXED, STATE_OPEN
from ..vulnerabilities.web.common import ALL as ALL_FINDINGS
from .api_mounts import api_mounts, open_mounts, overview_sources
from .api_tokens import TAB_TOKENS, TokenPage, scope_titles, template_values, token_view
from .apps import Apps
from .common import _client_ip
from .job_watch import job_metrics

_ROWS_SECONDS = 300
"""So lange gilt der gelesene Stand der Schwachstellen für die Messwerte: Prometheus fragt jede
Minute, der Stand ändert sich einmal am Tag."""


def _external_rows(database: Database, stale_seconds: int) -> Callable[[], ExternalRows]:
    """Ergebnisse und Lebenszeichen der Zulieferer für die Messwerte (seit 3.10.0)."""
    external = ExternalProbes(database, stale_seconds)
    systems = SystemRepository(database)

    def read() -> ExternalRows:
        return ExternalRows(
            results=external.results(),
            collectors=external.collectors(),
            tags=systems.server_tags(),
        )

    return read


def _extra_families(
    settings: Settings, apps: Apps, database: Database, systems_app: FastAPI | None
) -> tuple[Callable[[datetime], list[Family]], ...]:
    """Reihen der Ticket-Übersicht und des Reifegrads (seit 3.29.0), kurz gemerkt: Beide ändern
    sich höchstens mit einem Abruf bzw. einer Meldung, nicht von Minute zu Minute."""
    builders: list[Callable[[datetime], list[Family]]] = []
    zone = settings.display_timezone

    def kept(read: Callable[[datetime], list[Family]]) -> Callable[[datetime], list[Family]]:
        cache: list[tuple[float, list[Family]]] = []

        def cached(now: datetime) -> list[Family]:
            moment = time.monotonic()
            if cache and moment - cache[0][0] < _ROWS_SECONDS:
                return cache[0][1]
            families = read(now)
            cache[:] = [(moment, families)]
            return families

        return cached

    if apps.ticketboard is not None:
        from ..jobs import JOB_TICKETBOARD, last_runs
        from ..ticketboard.repository import BoardRepository
        from ..ticketboard.states import StateRepository

        board, states = BoardRepository(database), StateRepository(database)

        def tickets(now: datetime) -> list[Family]:
            today = now.astimezone(zone).date()
            counts = board.counts(today - timedelta(days=14))
            newest = max((count.day for count in counts), default=None)
            run = last_runs(database).get(JOB_TICKETBOARD)
            return ticket_families(
                TicketRows(
                    counts=[
                        (c.project, c.stale, c.due_passed, c.unassigned)
                        for c in counts
                        if c.day == newest
                    ],
                    states=[
                        (c.project, c.state, c.category, c.count)
                        for c in states.on(states.last_day())
                    ],
                    done_today={
                        project: count for project, (count, _) in states.done(today, today).items()
                    },
                    fetched_at=run.finished_at if run is not None and run.ok else None,
                )
            )

        builders.append(kept(tickets))
    if systems_app is not None:
        # Seit 3.60.0: Auslastung je Server und ihre Schwellen (Vorgabe oder eigene). Ungemerkt:
        # eine kleine Abfrage, und ein neuer Wert soll beim nächsten Abruf dastehen.
        from ..monitoring.metrics_extra import LoadRow, load_families
        from ..systems import load as system_load

        load_store = system_load.LoadStore(database)
        monitoring = settings.monitoring
        load_defaults = system_load.Limits(
            monitoring.cpu_warn_percent,
            monitoring.cpu_critical_percent,
            monitoring.memory_warn_percent,
            monitoring.memory_critical_percent,
        )

        def loads(now: datetime) -> list[Family]:
            rows = []
            for system_id, name, item in load_store.named():
                if not item.fresh(now):
                    continue
                limits = item.limits(load_defaults)
                thresholds = (
                    {}
                    if item.off
                    else {
                        (system_load.CPU, system_load.WARNING): limits.cpu_warn / 100,
                        (system_load.CPU, system_load.CRITICAL): limits.cpu_critical / 100,
                        (system_load.MEMORY, system_load.WARNING): limits.memory_warn / 100,
                        (system_load.MEMORY, system_load.CRITICAL): limits.memory_critical / 100,
                    }
                )
                rows.append(
                    LoadRow(
                        name,
                        system_id,
                        cpu=item.cpu_ratio,
                        memory_available=item.memory_ratio,
                        memory_available_bytes=item.memory_available,
                        thresholds=thresholds,
                    )
                )
            return load_families(rows)

        builders.append(loads)

        # Seit 3.60.0: Dienste, die auf eine Voraussetzung warten, die niemand gerade startet.
        from ..monitoring.metrics_extra import waiting_families

        starter = getattr(systems_app.state, "autostart", None)

        def waiting(now: datetime) -> list[Family]:
            found = starter.waiting() if starter is not None else []
            return waiting_families(
                [(item.server, item.system_id, item.name, item.requirements) for item in found]
            )

        builders.append(waiting)
    if apps.automic is not None:
        # Seit 3.40.0: Läufe aus Automic. Der Abruf läuft alle paar Minuten; eine Minute merken
        # reicht, damit Prometheus nicht bei jeder Abfrage alle Läufe durchrechnet.
        from ..automic.metrics import automic_families

        automic_state = apps.automic.state
        automic_settings = settings.automic
        automic_cache: list[tuple[float, list[Family]]] = []

        def automic_rows(now: datetime) -> list[Family]:
            moment = time.monotonic()
            if automic_cache and moment - automic_cache[0][0] < 60:
                return automic_cache[0][1]
            # Seit 4.13.0: Läufe, deren Agent zu einem Server gehört, tragen dessen server_id.
            families = automic_families(
                automic_state.evaluate(), automic_settings, automic_state.server_index().find
            )
            automic_cache[:] = [(moment, families)]
            return families

        builders.append(automic_rows)
    if apps.licenses is not None:
        # Seit 3.41.0: Lizenzen und Zugänge. Fristen ändern sich mit dem Tag; kurz merken genügt.
        from ..licenses.metrics import license_families

        licenses_state = apps.licenses.state
        builders.append(kept(lambda now: license_families(licenses_state.evaluate(), now)))
    if apps.sap is not None:
        # Seit 3.45.0: SAP. Kurz gemerkt; „veraltet“ verschiebt sich höchstens um eine Minute.
        from ..sap.metrics import sap_families

        sap_repository = apps.sap.state.repository
        sap_settings = settings.sap
        builders.append(kept(lambda now: sap_families(sap_repository.systems(), sap_settings, now)))
    if apps.monitoring is not None:
        # Seit 3.42.0: Push-Prüfungen. Nicht gemerkt: „veraltet“ hängt an der Minute.
        from ..monitoring.pushchecks import PushCheckRepository, push_families

        push_repository = PushCheckRepository(database)
        push_minutes = settings.monitoring.push_interval_minutes
        builders.append(lambda now: push_families(push_repository.all(), now, push_minutes))
    if systems_app is not None:
        from ..systems.maturity import CHECK_TITLES, summarize

        def maturity(now: datetime) -> list[Family]:
            ratings = systems_app.state.maturity_ratings()
            summary = summarize(ratings)
            return maturity_families(
                MaturityRows(
                    average=summary.average,
                    bands=summary.bands,
                    checks=[
                        (item.key, CHECK_TITLES[item.key], item.passed, item.failed)
                        for item in summary.checks
                    ],
                    servers=[
                        (rating.system.name, rating.system.id, rating.score)
                        for rating in ratings
                        if rating.score is not None
                    ],
                    levels=[
                        (rating.system.name, rating.system.id, rating.band)
                        for rating in ratings
                        if rating.score is not None
                    ],
                )
            )

        builders.append(kept(maturity))
    return tuple(builders)


def _ad_group_rows(
    settings: Settings, apps: Apps
) -> Callable[[datetime], list[AdGroupWatch]] | None:
    """Beobachtete AD-Gruppen für die Messwerte (seit 3.25.0): Zahl der Änderungen im Fenster
    der Warnung und ob die letzte Prüfung scheiterte. Ohne Personen."""
    config = settings.adwatch
    if apps.adwatch is None or not config.alert or not config.groups:
        return None
    repository = apps.adwatch.state.repository

    def read(now: datetime) -> list[AdGroupWatch]:
        # Seit 3.63.0 ohne Änderungen, die als geklärt markiert sind.
        counts = repository.open_changes(now - timedelta(hours=config.alert_hours))
        return [
            AdGroupWatch(
                domain=group.domain,
                group=group.name,
                changes=counts[group.id][0] if group.id in counts else 0,
                last_change=counts[group.id][1] if group.id in counts else None,
                failed=group.checked_at is not None and not group.ok,
                members=group.members if group.baseline_at is not None else None,
                team=group.team,
            )
            for group in repository.groups()
        ]

    return read


def _vulnerability_rows(settings: Settings, apps: Apps) -> Callable[[], VulnerabilityRows] | None:
    """Stand der Anwendung „Schwachstellen“ für die Messwerte (seit 3.6.0), kurz gemerkt."""
    if apps.vulnerabilities is None:
        return None
    repository = apps.vulnerabilities.state.repository
    config = settings.vulnerabilities
    kept: list[tuple[float, VulnerabilityRows]] = []

    def read() -> VulnerabilityRows:
        now = time.monotonic()
        if kept and now - kept[0][0] < _ROWS_SECONDS:
            return kept[0][1]
        last_success = repository.last_success()
        rows = VulnerabilityRows(
            open=repository.findings(config, state=STATE_OPEN, limit=ALL_FINDINGS),
            fixed=repository.findings(config, state=STATE_FIXED, limit=ALL_FINDINGS),
            last_success=last_success,
            fetch_since=(last_success or repository.first_run()) if config.enabled else None,
            limit=config.metrics_max,
            changes=repository.changes(1).get(utc_now().date().isoformat(), {}),
        )
        kept[:] = [(now, rows)]
        return rows

    return read


TAB_ENDPOINTS = "endpunkte"
# Seit 2026-12-23 ein eigener Reiter: Anmeldung mit dem Token und das Format der Fehler.
TAB_START = "anmeldung"


@dataclass(frozen=True)
class EndpointGroup:
    """Die Endpunkte einer Anwendung auf der Seite ``/api`` (seit 4.0.0)."""

    scope: str
    title: str
    paths: str
    """Wofür ein Token dieser Anwendung gilt, wie im Formular der Tokens."""
    endpoints: tuple[dict[str, object], ...]


def endpoint_groups(
    endpoints: list[dict[str, object]], scopes: dict[str, str]
) -> list[EndpointGroup]:
    """Die Endpunkte je Geltungsbereich, in der Reihenfolge der Tokens; ein Bereich ohne Titel
    (etwa Monitoring ohne eigene Anwendung) kommt danach mit dem Tag des ersten Endpunkts."""
    by_scope: dict[str, list[dict[str, object]]] = {}
    for endpoint in endpoints:
        by_scope.setdefault(str(endpoint["scope"]), []).append(endpoint)
    order = [s for s in scopes if s in by_scope] + [s for s in by_scope if s not in scopes]
    return [
        EndpointGroup(
            scope=scope,
            title=scopes.get(scope) or str(by_scope[scope][0]["tag"]) or scope,
            paths=(
                f"{API_PREFIX}/overview, /suggestions"
                if scope == SCOPE_PORTAL
                else f"{API_PREFIX}/{scope}"
            ),
            endpoints=tuple(by_scope[scope]),
        )
        for scope in order
    ]


@dataclass(frozen=True)
class ApiPages:
    """Was ``install_api`` den Routen der Tokens (``api_tokens.py``) weiterreicht."""

    scopes: dict[str, str]
    """Geltungsbereiche der Tokens: Kennung → Titel."""
    token_page: TokenPage


def install_api(
    app: FastAPI,
    settings: Settings,
    apps: Apps,
    suggestion_store: SuggestionStore,
    tokens: ApiTokenStore,
    *,
    current_session: Callable[[Request], Session | None],
    login_redirect: Callable[[str | None], RedirectResponse],
    render: Render,
) -> ApiPages:
    certificates_app = apps.certificates
    systems_app = apps.systems
    software_app = apps.software
    certificate_repository = apps.certificate_repository

    # --- API für Skripte --------------------------------------------------------------------
    # Zentral für alle Anwendungen unter /api/v1, angemeldet wird mit dem Token des Clients.
    # Die Übersicht der Endpunkte (/api) sehen angemeldete Benutzer.

    metrics: Callable[[], str] | None = None
    certificate_reader = CertificateReader(
        certificate_repository,
        settings.certificates,
        settings.azure_devops,
        monitor=certificates_app.state.monitor if certificates_app else None,
    )
    if apps.monitoring is not None:
        cert_settings = settings.certificates
        sources = build_sources(
            list_view=systems_app.state.list_view if systems_app else None,
            certificate_repository=certificate_repository if certificates_app else None,
            certificate_settings=cert_settings if certificates_app else None,
            monitor_views=(
                certificates_app.state.monitor.views
                if certificates_app is not None and cert_settings.monitoring.enabled
                else None
            ),
            report_endpoints=cert_settings.monitoring.notify != "off",
            # Seit 3.4.0: dieselben Zeilen wie die Lese-API, für die Tabellen in Grafana.
            certificate_rows=(
                (lambda: certificate_reader.list(None, False)) if certificates_app else None
            ),
            monitor_rows=certificate_reader.monitor_targets if certificates_app else None,
            software_updates=software_app.state.repository.updates if software_app else None,
            vulnerabilities=_vulnerability_rows(settings, apps),
            ad_groups=_ad_group_rows(settings, apps),
            extra=(
                *_extra_families(settings, apps, Database(settings.database_path), systems_app),
                # Seit 4.0.0: Ablauf der API-Tokens, für den Alarm 14 Tage vorher.
                lambda now: api_token_families(
                    [
                        (token.client, token.expires_at.timestamp())
                        for token in tokens.all()
                        if token.expires_at is not None and token.revoked_at is None
                    ]
                ),
                job_metrics(settings, apps, Database(settings.database_path)),
            ),
            maintenance=(
                AvailabilityRepository(systems_app.state.repository.database).in_maintenance_now
                if systems_app
                else None
            ),
            external_probes=(
                _external_rows(
                    systems_app.state.repository.database,
                    settings.monitoring.collector_stale_seconds,
                )
                if systems_app
                else None
            ),
            base_url=settings.base_url or "",
        )

        def collect_metrics() -> str:
            return collect(sources, utc_now())

        metrics = collect_metrics

    mounts = api_mounts(settings, apps, suggestion_store, certificate_reader)
    scopes = scope_titles(mounts)
    api_app = create_api(
        settings,
        client_ip=_client_ip,
        suggestion_store=suggestion_store,
        tokens=tokens,
        mounts=mounts,
        overview_sources=overview_sources(apps, certificate_reader),
        monitoring_metrics=metrics,
        scrape_token=(
            (lambda: read_scrape_token(settings.monitoring))
            if settings.monitoring.enabled
            else None
        ),
        open_mounts=open_mounts(settings, _client_ip),
    )
    app.state.api = api_app
    app.mount(API_PREFIX, api_app)

    def page(
        request: Request,
        session: Session,
        *,
        tab: str = TAB_TOKENS,
        open_all: bool = False,
        status_code: int = 200,
        **extra: Any,
    ) -> Response:
        """Die Seite ``/api``. Reiter: die Endpunkte je Anwendung, Anmeldung und Fehler und, nur
        für Admins, die Tokens. Bis 3.x trennte sie „Funktionale API“ (schreibt) und
        „Monitoring-API“ (liest); seit 4.0.0 gilt ein Token je Anwendung, also steht die Seite
        auch so."""
        everything = describe_endpoints(api_app)
        admin = session.user.is_admin
        if tab == TAB_TOKENS and not admin:
            tab = TAB_ENDPOINTS
        view = token_view(tokens, scopes, utc_now()) if admin else None
        return render(
            request,
            "api.html",
            session,
            active="api",
            endpoint_count=len(everything),
            endpoint_groups=endpoint_groups(everything, scopes),
            tab=tab,
            tab_start=TAB_START,
            api_prefix=API_PREFIX,
            api_enabled=tokens.exists(),
            example_base=settings.base_url or "https://portal.example.com",
            open_all=open_all,
            error_codes=CODE_TEXTS,
            token_view=view,
            token_scopes=scopes,
            **template_values(),
            **{"error": None, "token_form": None, "revealed": None, **extra},
            status_code=status_code,
        )

    @app.get("/api", response_class=HTMLResponse)
    def api_overview(request: Request, open: str = "", tab: str = "") -> Response:
        session = current_session(request)
        if session is None:
            return login_redirect("/api")
        current = tab if tab in (TAB_TOKENS, TAB_START) else TAB_ENDPOINTS
        return page(request, session, tab=current, open_all=open == "all")

    @app.get("/api/openapi.json", include_in_schema=False)
    def api_schema(request: Request) -> Response:
        if current_session(request) is None:
            return login_redirect("/api")
        return JSONResponse(api_app.openapi())

    return ApiPages(scopes=scopes, token_page=page)
