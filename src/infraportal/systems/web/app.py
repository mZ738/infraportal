"""Server / Systeme: Dienste, Vorlagen, gemeinsame Helfer und die Router."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import FormData
from starlette.exceptions import HTTPException as StarletteHTTPException

from ... import bulkedit, edits, hostnames, saphosts
from ...alertnotes import AlertNotes
from ...audit import AuditLog
from ...audit import note as audit_note
from ...config import FIREWALL_APP, SAP_APP, Settings
from ...db import Database, utc_now
from ...dnslookup import Lookup
from ...followups import Followups, Gone
from ...repository import Session
from ...security import tokens_equal
from ...suggestions import SuggestionStore
from ...ui.kit import (
    datetime_formatter,
    form_str,
    install_error_page,
    install_security,
    make_templates,
    page_context,
)
from ..api import STALE_DAYS
from ..autostart import AutoStarter
from ..checks import CheckService
from ..cleared import ClearedStore
from ..connection_store import ConnectionStore
from ..control import ServerControl
from ..dependencies import DependencyReader
from ..health import HealthService, HealthSettings
from ..inventory import InventoryService
from ..journal import JournalStore
from ..models import INVENTORY_AUTO, SystemRecord
from ..owners import OwnerStore
from ..patchstate import STATE_MISSING
from ..repositories import SystemRepository
from ..runtime_checks import RuntimeClearedStore
from ..suggestion_field import SystemSuggestionField
from ..watch import WatchStore
from . import (
    bulk,
    changes,
    compare,
    connection_form,
    connections,
    control,
    dependencies,
    detail,
    lists,
    maturity,
    patches,
    patchsearch,
)
from . import cleared as cleared_web
from . import journal as journal_web
from . import runtimes as runtimes_web
from .common import (
    _FLASH,
    _FORM_PART_BYTES,
    _MAX_BODY_BYTES,
    _PACKAGE_DIR,
    DISK_FULL_PERCENT,
    FILTER_CERT_EXPIRING,
    FILTER_DEFENDER,
    FILTER_DISK_FILLING,
    FILTER_DISK_FULL,
    FILTER_EXTERNAL,
    FILTER_FAILED,
    FILTER_PATCH_MISSING,
    FILTER_REBOOT,
    FILTER_RESTART,
    FILTER_RUNTIME,
    FILTER_SERVICE,
    FILTER_SUPPORT,
    FILTER_TASK,
    FILTER_UNKNOWN_CERT,
    INVENTORY_FILTERS,
    PREFIX,
    ListView,
)
from .context import (
    AkteSources,
    MonitorView,
    ServerBulk,
    ServerForm,
    ServerRow,
    SystemsContext,
)
from .server_form_return import BACK_CERTIFICATES, BACK_FIREWALL


def create_app(
    settings: Settings,
    database: Database,
    *,
    server_of: Callable[[int], object | None],
    server_bulk: ServerBulk[Any],
    server_form: ServerForm,
    server_parts: Callable[[int], Sequence[Gone]],
    firewall_server_id: Callable[[str], int | None] | None = None,
    certificate_count: Callable[[str], int] | None = None,
    monitor_views: Callable[[], Sequence[MonitorView]] | None = None,
    software_updates: Callable[[int], list] | None = None,
    vulnerability_counts: Callable[[], dict[int, dict[int, int]]] | None = None,
    licenses_for_system: Callable[[int], tuple[list, list]] | None = None,
    reachability: Callable[[int], object] | None = None,
    task_backlinks: Callable[..., object] | None = None,
    audit: AuditLog | None = None,
    suggestion_store: SuggestionStore | None = None,
    alert_notes: AlertNotes | None = None,
    followups: Followups | None = None,
    akte: AkteSources | None = None,
) -> FastAPI:
    """Die Rückrufe liefern Querverweise, wenn die jeweilige Anwendung läuft.

    Immer da, auch ohne die Anwendung Firewall-Management, sind die Stammdaten der Server
    (``web/server_bridge.py``): ``server_of`` liefert die Angaben zu einem System,
    ``server_bulk`` die Sammelbearbeitung, ``server_form`` baut den Router des
    Serverformulars (``firewall/web/serverform.py``, die Repositories sind schon gesetzt),
    ``server_parts`` nennt, was beim Löschen mitgeht.
    ``firewall_server_id``: Nummer des gleichnamigen Servers im Firewall-Management.
    ``certificate_count``: Zertifikate, bei denen das System unter Server / System steht.
    ``monitor_views``: Überwachungsziele des Zertifikatsinventars.
    ``software_updates``: verfügbare Updates je System aus der Anwendung Software (1.39.0).
    ``reachability``: Prüfungen, Zulieferer und Wartungsfenster je System aus dem Monitoring.
    ``akte``: Funde und Firewall-Regeln je System für die Reiter der Server-Akte.
    """
    repository = SystemRepository(database)
    inventory = InventoryService(
        database, settings.inventory, history_days=settings.systems_history_days
    )
    app = FastAPI(title="Server / Systeme", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.repository = repository
    app.state.inventory = inventory
    health = HealthService(
        repository,
        HealthSettings(
            patch_grace_days=settings.systems_patch_grace_days,
            uptime_warn_days=settings.systems_uptime_warn_days,
            forecast_window_days=settings.systems_forecast_window_days,
            forecast_warn_days=settings.systems_forecast_warn_days,
            forecast_jump_percent=settings.systems_forecast_jump_percent,
        ),
        zone=settings.display_timezone,
    )

    # Seit 3.51.0: Dienst starten und Server neu starten, mit dem eingegebenen Konto; der
    # automatische Start je Dienst läuft mit dem Konto der Inventarisierung, nach jeder
    # gespeicherten Abfrage. Solange er noch versucht, meldet die Prüfung den Dienst nicht.
    server_control = ServerControl(settings.inventory)
    app.state.control = server_control
    autostart = AutoStarter(database, settings.inventory, control=server_control, audit=audit)
    app.state.autostart = autostart
    inventory.after_store = autostart.after_store
    watch = WatchStore(database)
    dependency_reader = DependencyReader(database)
    cleared_store = ClearedStore(database)
    runtime_cleared = RuntimeClearedStore(database)
    checks = CheckService(
        repository,
        settings.systems_checks,
        autostart.pending,
        watch.everything,
        cleared_store.everything,
        runtime_cleared.everything,
        zone=settings.display_timezone,
        weaknesses=akte.maturity.weaknesses if akte is not None else None,
    )
    app.state.checks = checks

    # Eigene Vorlagen zuerst, dann die des Portals (gemeinsame Leiste _portalbar.html).
    templates = make_templates(
        _PACKAGE_DIR,
        PREFIX,
        settings.display_timezone,
        database=database,
        task_backlinks=task_backlinks,
    )
    local_datetime = datetime_formatter(settings.display_timezone)

    def days_since(value: datetime) -> int:
        return max(0, (utc_now() - value).days)

    templates.env.globals["days_since"] = days_since
    templates.env.globals["stale_days"] = STALE_DAYS
    # Eine Ticket-Nr. aus Ziffern im Verlauf verlinkt das Arbeitselement in Azure DevOps.
    devops = settings.azure_devops
    templates.env.globals["ticket_url"] = devops.work_item_url_without_project if devops else None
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
            {**page_context(request, session, _FLASH), **context},
            status_code=status_code,
        )

    install_error_page(app, templates)

    def load(system_id: int) -> SystemRecord:
        system = repository.get_system(system_id)
        if system is None:
            raise StarletteHTTPException(status_code=404)
        return system

    def note(request: Request, session: Session, action: str, target: str = "") -> None:
        audit_note(request, audit, session.user.username, action, target=target)

    def proposal(system: SystemRecord, use_dns: bool) -> str:
        """Vorschlag für den FQDN: aus der letzten Meldung, auf Wunsch auch aus dem DNS."""
        try:
            if use_dns:
                return hostnames.complete(
                    system.name, settings.dns_search_suffixes, hint=system.fqdn
                )
            return hostnames.complete(system.name, hint=system.fqdn, finder=lambda *_: Lookup(""))
        except hostnames.HostnameError:
            return ""

    def names_page(
        request: Request,
        session: Session,
        *,
        use_dns: bool,
        result: tuple[str, str] | None = None,
        status_code: int = 200,
    ) -> Response:
        rows = [
            (system, proposal(system, use_dns), edits.marked({"name": system.name}))
            for system in repository.incomplete_systems()
        ]
        return render(
            request,
            "names.html",
            session,
            rows=rows,
            proposals=sum(1 for _, name, _ in rows if name),
            dns=use_dns,
            result=result,
            status_code=status_code,
        )

    def filtered(query: str, status: str) -> ListView:
        """Server zur Suche und zum Statusfilter, für die Liste und ihren Export gleich."""
        everything = repository.list_systems()
        systems = repository.list_systems(query) if query else everything
        states = inventory.states()
        # Nur „automatisch“ fragt das Portal ab (seit 3.1.0): Steht ein Server inzwischen auf
        # „extern“ oder „keine“, zählt das letzte gescheiterte Ergebnis von davor nicht mehr.
        auto_ids = {system.id for system in everything if system.inventory == INVENTORY_AUTO}
        failed_ids = {sid for sid, state in states.items() if state.failed and sid in auto_ids}
        full_ids = {
            system.id
            for system in everything
            if system.fullest_disk and system.fullest_disk.used_percent >= DISK_FULL_PERCENT
        }
        now = utc_now()
        assessed = health.assess(everything, now)
        missing_ids = {sid for sid, h in assessed.items() if h.patch.state == STATE_MISSING}
        reboot_ids = {system.id for system in everything if system.reboot_pending}
        warn_days = health.settings.forecast_warn_days
        filling_ids = {sid for sid, h in assessed.items() if h.filling(warn_days)}
        # Seit 2.15.0 aus den Prüfungen, ohne selbstsignierte Zertifikate.
        findings = checks.assess(everything, now)
        unknown = {
            sid: len(f.unknown_certificates)
            for sid, f in findings.items()
            if f.unknown_certificates
        }
        check_ids = {
            FILTER_SERVICE: {sid for sid, f in findings.items() if f.stopped_services},
            FILTER_SUPPORT: {sid for sid, f in findings.items() if f.support_flag},
            FILTER_CERT_EXPIRING: {sid for sid, f in findings.items() if f.expiring_certificates},
            FILTER_TASK: {sid for sid, f in findings.items() if f.failed_tasks},
            FILTER_RESTART: {sid for sid, f in findings.items() if f.restarts},
            FILTER_DEFENDER: {sid for sid, f in findings.items() if f.defender_problems},
            FILTER_RUNTIME: {sid for sid, f in findings.items() if f.runtime_findings},
        }
        inventory_ids = {
            key: {system.id for system in everything if system.inventory == mode}
            for key, mode in INVENTORY_FILTERS.items()
        }
        external_ids = {system.id for system in everything if system.external}
        wanted = {
            **inventory_ids,
            FILTER_EXTERNAL: external_ids,
            FILTER_FAILED: failed_ids,
            FILTER_DISK_FULL: full_ids,
            FILTER_UNKNOWN_CERT: set(unknown),
            FILTER_PATCH_MISSING: missing_ids,
            FILTER_REBOOT: reboot_ids,
            FILTER_DISK_FILLING: filling_ids,
            **check_ids,
        }.get(status)
        if wanted is not None:
            systems = [system for system in systems if system.id in wanted]
        return ListView(
            systems,
            len(everything),
            states,
            failed_ids,
            full_ids,
            unknown,
            assessed,
            missing_ids,
            reboot_ids,
            filling_ids,
            sum(1 for system in everything if not system.name_complete),
            findings,
            check_ids,
            inventory_ids,
            external_ids,
            repository.server_tags(),
        )

    # Die API liest dieselbe Auswertung wie die Liste (seit 2.14.0).
    app.state.list_view = lambda: filtered("", "")
    app.state.forecast_warn_days = health.settings.forecast_warn_days

    # Seit 3.69.0: SAP-Systeme unter den Servern ihrer HANA-Datenbanken.
    sap_links = (lambda: saphosts.links(database)) if settings.is_enabled(SAP_APP) else None
    ctx = SystemsContext(
        settings=settings,
        repository=repository,
        inventory=inventory,
        render=render,
        note=note,
        load=load,
        local_datetime=local_datetime,
        filtered=filtered,
        health=health,
        proposal=proposal,
        names_page=names_page,
        firewall_server_id=firewall_server_id,
        certificate_count=certificate_count,
        monitor_views=monitor_views,
        software_updates=software_updates,
        vulnerability_counts=vulnerability_counts,
        licenses_for_system=licenses_for_system,
        reachability=reachability,
        server_of=server_of,
        server_parts=server_parts,
        checks=checks,
        autostart=autostart,
        watch=watch,
        cleared=cleared_store,
        dependencies=dependency_reader,
        akte=akte or AkteSources(),
        sap_links=sap_links,
        followups=followups,
    )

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
            if not tokens_equal(form_str(form.get("csrf_token")), expected_csrf):
                raise StarletteHTTPException(status_code=403)
            yield form

    def saved_url(server_id: int, system_id: int | None, back: str, message: str, hint: str) -> str:
        dns = f"&dns={hint}" if hint else ""
        if back == BACK_FIREWALL:
            return f"/{FIREWALL_APP}/servers/{server_id}?msg={message}{dns}"
        if back == BACK_CERTIFICATES and message == "server_added":
            message = "server_added_tab"
        return f"{PREFIX}/systems/{system_id}?msg={message}{dns}"

    def cancel_url(server: ServerRow | None, system_id: int | None, back: str) -> str:
        if back == BACK_FIREWALL:
            return f"/{FIREWALL_APP}/servers/{server.id}" if server else f"/{FIREWALL_APP}/"
        return f"{PREFIX}/systems/{system_id}" if system_id else f"{PREFIX}/"

    store = suggestion_store or SuggestionStore(
        database, settings.enabled_apps, system_field=SystemSuggestionField()
    )
    # Seit 2.5.0: Server anlegen und bearbeiten (vorher nur im Firewall-Management).
    app.include_router(
        server_form(
            settings=settings,
            suggestion_store=store,
            render=render,
            read_form=read_form,
            note=note,
            prefix=PREFIX,
            saved_url=saved_url,
            cancel_url=cancel_url,
            system_fields=True,
        )
    )

    @app.get("/systems/{system_id}/edit")
    def system_edit(system_id: int) -> Response:
        """„Bearbeiten“ auf der Seite eines Servers: das Serverformular, ohne Server im
        Firewall-Management das Anlegen mit vorbelegtem Namen."""
        system = load(system_id)
        server_id = repository.system_server_id(system.id)
        target = (
            f"{PREFIX}/servers/{server_id}/edit"
            if server_id is not None
            else f"{PREFIX}/servers/new?system={system.id}"
        )
        return RedirectResponse(target, status_code=303)

    # Seit 3.46.0: Sammelbearbeitung der Übersicht (Stammdaten der Server, firewall/bulk.py).
    def choices(key: str) -> list[str]:
        return list(store.for_forms().get(key, []))

    app.include_router(bulk.create_router(ctx, server_bulk, choices))
    templates.env.globals.update(
        # Seit 4.13.0 mit „Verantwortlich“ und „Vertretung“ (bulk.owner_fields).
        bulk_fields=bulk.fields(server_bulk, choices, OwnerStore(repository.database)),
        bulk_modes=bulkedit.MODES,
    )
    # Reihenfolge der Router = Reihenfolge der Routen, wie vor der Aufteilung (2.0.0).
    app.include_router(lists.create_router(ctx))
    app.include_router(patches.create_router(ctx))
    app.include_router(patchsearch.create_router(ctx))
    app.include_router(compare.create_router(ctx))
    # Seit 3.26.0: Reifegrad je Server; ``record`` hält den Stand des Tages fest (Zeitplan).
    maturity_router, app.state.maturity_record, app.state.maturity_ratings = maturity.create_router(
        ctx
    )
    app.include_router(maturity_router)
    app.include_router(control.create_router(ctx, server_control, autostart, watch))
    # Seit 3.63.0: Befunde aus einem Ereignis als geklärt markieren.
    app.include_router(cleared_web.create_router(ctx, cleared_store, alert_notes or AlertNotes()))
    # Seit 3.72.0: Laufzeiten (PHP, Java, .NET) über alle Server, Export und „geklärt“.
    app.include_router(
        runtimes_web.create_router(ctx, runtime_cleared, alert_notes or AlertNotes())
    )
    # Seit 3.62.0: Abhängigkeiten zwischen Diensten pflegen und als Baum zeigen.
    app.include_router(
        dependencies.create_router(ctx, autostart, dependency_reader, sap_links=sap_links)
    )
    # Verbindungen zwischen Servern: Netzgraph, Liste und die von Hand gepflegten.
    app.include_router(connections.create_router(ctx))
    app.include_router(connection_form.create_router(ctx, ConnectionStore(database)))
    app.include_router(detail.create_router(ctx))
    app.include_router(changes.create_router(ctx))
    # Von Hand eingetragene Änderungen im Verlauf.
    app.include_router(journal_web.create_router(ctx, JournalStore(database)))
    return app
