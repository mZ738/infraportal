"""Server / Systeme: Seite eines Systems."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import timedelta

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from ... import edits, teamscope
from ...config import (
    CERTIFICATES_APP,
    FIREWALL_APP,
    LICENSES_APP,
    MONITORING_APP,
    SAP_APP,
    SOFTWARE_APP,
    VULNERABILITIES_APP,
)
from ...crosslinks import match_reason
from ...db import utc_now
from ...ui.kit import SessionDep, can_write, may_write_in, sees
from ..checks import (
    CERT_WARN_DAYS,
    RESTART_DAYS,
    SUPPORT_ENDED,
    SUPPORT_ENDING,
    SUPPORT_SOURCE,
    is_windows_task,
)
from ..cleared import Cleared
from ..inventory import METHOD_SSH, METHOD_TITLES, REASON_TITLES
from ..journal import JournalEntry, JournalStore
from ..load import Limits, LoadStore
from ..models import INVENTORY_AUTO, INVENTORY_TITLES, Change
from ..owners import OwnerStore
from ..runtime_support import SOURCE as RUNTIME_SOURCE
from ..watch import Unwatched, watchable
from .common import DISK_FULL_PERCENT
from .connections import network_for, view_context
from .context import SystemsContext
from .edit_values import load_values, owner_values
from .rating import server_rating
from .server_form_return import DNS_HINTS

AKTE_LIMIT = 25
"""So viele Zeilen zeigt ein Reiter einer anderen Anwendung höchstens; der Rest steht dort."""


def create_router(ctx: SystemsContext) -> APIRouter:
    router = APIRouter()
    settings = ctx.settings
    repository = ctx.repository
    inventory = ctx.inventory
    render = ctx.render
    load = ctx.load
    firewall_server_id = ctx.firewall_server_id
    certificate_count = ctx.certificate_count
    monitor_views = ctx.monitor_views
    software_updates = ctx.software_updates
    health = ctx.health

    @router.get("/systems/{system_id}", response_class=HTMLResponse)
    def system_detail(
        request: Request, system_id: int, session: SessionDep, q: str = ""
    ) -> Response:
        system = load(system_id)
        query = q.strip()[:200]
        software = repository.software(system.id)
        all_services = repository.services(system.id)
        # Seit 1.38.0 standardmäßig ohne Windows-eigene Dienste; ?dienste=alle zeigt alle.
        show_all_services = request.query_params.get("dienste") == "alle"
        services = (
            all_services if show_all_services else [s for s in all_services if not s.is_windows]
        )
        service_query = request.query_params.get("dienst", "").strip()[:200]
        if service_query:
            needle_s = service_query.casefold()
            services = [
                item
                for item in services
                if needle_s in item.name.casefold()
                or needle_s in item.display_name.casefold()
                or needle_s in item.account.casefold()
            ]
        if query:
            needle = query.casefold()
            software = [
                item
                for item in software
                if needle in item.name.casefold()
                or needle in item.version.casefold()
                or needle in item.publisher.casefold()
            ]
        firewall_id = None
        if firewall_server_id is not None and sees(request, FIREWALL_APP):
            firewall_id = firewall_server_id(system.name)
        certificates = None
        monitoring = None
        if sees(request, CERTIFICATES_APP):
            if certificate_count is not None:
                certificates = certificate_count(system.name)
            if monitor_views is not None:
                monitoring = [
                    (view, reason)
                    for view in monitor_views()
                    if (
                        reason := match_reason(
                            view.target.host, view.target.address, system.name, system.ip_addresses
                        )
                    )
                ]
        updates = None
        if software_updates is not None and sees(request, SOFTWARE_APP):
            updates = software_updates(system.id)
        # Seit 3.5.0: offene Schwachstellen des Servers, wenn der Benutzer die Anwendung sieht.
        vulnerabilities = None
        if ctx.vulnerability_counts is not None and sees(request, VULNERABILITIES_APP):
            vulnerabilities = ctx.vulnerability_counts().get(system.id, {})
        # Seit 3.41.0: Lizenzen und Zugänge des Servers, wenn der Benutzer die Anwendung sieht.
        licensed = None
        if ctx.licenses_for_system is not None and sees(request, LICENSES_APP):
            licensed = ctx.licenses_for_system(system.id)
        # Reiter anderer Anwendungen: nur mit Zugang zur Anwendung, und nur, wenn sie läuft
        # (sonst fehlt der Rückruf). Ohne Inhalt entsteht kein Reiter (detail.html).
        vuln_findings: Sequence[object] = ()
        vuln_hosts: Sequence[object] = ()
        if vulnerabilities and ctx.akte.vulnerabilities is not None:
            vuln_findings, vuln_hosts = ctx.akte.vulnerabilities(system.id, AKTE_LIMIT)
        firewall_rules = None
        if ctx.akte.firewall is not None and sees(request, FIREWALL_APP):
            firewall_rules = ctx.akte.firewall(system.id)
        # Regeln anderer Server mit diesem als Gegenstück: zweite Liste desselben Reiters.
        firewall_peers: Sequence[object] = ()
        if firewall_rules is not None and ctx.akte.firewall_referencing is not None:
            firewall_peers = ctx.akte.firewall_referencing(system.id)
        sap_databases = []
        if ctx.sap_links is not None and sees(request, SAP_APP):
            sap_databases = [item for item in ctx.sap_links() if item.system_id == system.id]
        network = network_for(ctx, request, system.id)
        # Verlauf: gemeldete und von Hand eingetragene Änderungen, jüngste zuerst;
        # ?verlauf=eingetragen zeigt nur die eingetragenen.
        reported = repository.changes(system.id)
        journal = JournalStore(repository.database).for_system(system.id)
        only_journal = request.query_params.get("verlauf") == "eingetragen"
        history: list[Change | JournalEntry] = [*journal]
        if not only_journal:
            history += reported
        history.sort(key=lambda change: change.changed_at, reverse=True)
        # Seit 3.9.0: Prüfungen der Erreichbarkeit, wenn der Benutzer das Monitoring sieht.
        # Der Rückruf fehlt, wenn die Anwendung Monitoring nicht läuft (web/apps.py).
        reachability = None
        if ctx.reachability is not None and sees(request, MONITORING_APP):
            reachability = ctx.reachability(system.id)
        # Seit 2.15.0: Prüfungen, geplante Aufgaben, Neustarts, IIS.
        now = utc_now()
        findings = ctx.checks.assess_one(system, now) if ctx.checks else None
        tasks = [
            t for t in repository.tasks(system.id).get(system.id, []) if not is_windows_task(t.path)
        ]
        server_certificates = repository.certificates(system.id)
        system_load = LoadStore(repository.database).for_system(system.id)
        owners = OwnerStore(repository.database).get(system.id)
        load_defaults = Limits(
            settings.monitoring.cpu_warn_percent,
            settings.monitoring.cpu_critical_percent,
            settings.monitoring.memory_warn_percent,
            settings.monitoring.memory_critical_percent,
        )
        by_thumbprint = {c.thumbprint: c for c in server_certificates if c.thumbprint}
        # Seit 3.51.0: Was die Prüfung meldet (automatisch, aber gestoppt), steht oben.
        stopped_names = {s.name for s in findings.stopped_services} if findings else set()
        services = sorted(services, key=lambda item: item.name not in stopped_names)
        iis = [
            (binding, by_thumbprint.get(binding.thumbprint))
            for binding in repository.iis_bindings(system.id).get(system.id, [])
        ]
        condition = health.assess_one(system, now)
        return render(
            request,
            "detail.html",
            session,
            system=system,
            maturity=(
                server_rating(
                    ctx,
                    request,
                    system,
                    findings,
                    condition,
                    has_vulnerability_tab=bool(vuln_findings),
                )
                if findings is not None
                else None
            ),
            software_updates=updates,
            vulnerabilities=vulnerabilities,
            reachability=reachability,
            monitoring_app=MONITORING_APP,
            vulnerabilities_app=VULNERABILITIES_APP,
            licensed=licensed,
            licenses_app=LICENSES_APP,
            akte_limit=AKTE_LIMIT,
            vuln_findings=vuln_findings,
            vuln_hosts=vuln_hosts,
            firewall_rules=firewall_rules,
            firewall_peers=firewall_peers,
            edit_rules=may_write_in(request, FIREWALL_APP),
            nets_locked=teamscope.current() is not None,
            sap_databases=sap_databases,
            sap_app=SAP_APP,
            connections_out=[c for c in network.connections if c.source.system_id == system.id],
            connections_in=[c for c in network.connections if c.target.system_id == system.id],
            connections_checked=network.checked,
            cx=view_context(request),
            # Seit 2.5.0: Knopf „Update“ an der installierten Anwendung (Name und Version).
            update_for={(u.installed_name.lower(), u.installed): u for u in updates or []},
            software_app=SOFTWARE_APP,
            software_visible=sees(request, SOFTWARE_APP),
            software=software,
            query=query,
            changes=history,
            only_journal=only_journal,
            history_mixed=bool(journal and reported),
            journal_editable=(
                {entry.id for entry in journal if entry.may_change(session.user)}
                if can_write(request)
                else set()
            ),
            firewall_id=firewall_id,
            firewall_app=FIREWALL_APP if sees(request, FIREWALL_APP) else None,
            certificates=certificates,
            certificates_app=CERTIFICATES_APP,
            monitoring=monitoring,
            inventory_titles=INVENTORY_TITLES,
            state=inventory.states().get(system.id),
            checking=inventory.checking(system.id),
            server=ctx.server_of(system.id) if ctx.server_of else None,
            dns_hint=DNS_HINTS.get(request.query_params.get("dns", "")),
            services=services,
            service_total=len(all_services),
            windows_services=sum(1 for s in all_services if s.is_windows),
            show_all_services=show_all_services,
            server_certificates=server_certificates,
            # Seit 2.17.0: Zertifikate ins Inventar übernehmen, wer dort schreiben darf.
            can_import_certificates=(
                certificates is not None
                and session.user.within(CERTIFICATES_APP).can_write
                and any(c.der and not c.inventory_id for c in server_certificates)
            ),
            cert_warn_until=now + timedelta(days=CERT_WARN_DAYS),
            now=now,
            findings=findings,
            # Seit 3.60.0: Auslastung und ihre Schwellen (Vorgabe des Monitorings oder eigene).
            load=system_load,
            load_fresh=system_load.fresh(now),
            load_limits=system_load.limits(load_defaults),
            load_defaults=load_defaults,
            load_form=edits.marked(load_values(system_load)),
            # Seit 3.66.0: Person, Vertretung und Freitext; zur Auswahl, wer den Server sieht.
            owners=owners,
            owners_form=edits.marked(owner_values(owners)),
            owner_candidates=(
                OwnerStore(repository.database).candidates(system.id) if can_write(request) else []
            ),
            failed_task_paths={t.path for t in findings.failed_tasks} if findings else set(),
            # Seit 3.63.0: als geklärt markierte Befunde (cleared.py).
            cleared=ctx.cleared.for_system(system.id) if ctx.cleared else Cleared(),
            cleared_task_paths=({t.path for t in findings.cleared_tasks} if findings else set()),
            # Seit 3.72.0: wann die Laufzeiten zuletzt gelesen wurden; None = noch nie.
            runtime_scan=repository.runtime_scans().get(system.id),
            runtime_warn_days=settings.systems_checks.runtime_warn_days,
            runtime_source=RUNTIME_SOURCE,
            stopped_service_names=stopped_names,
            # Seit 3.51.0: Dienst starten und Neustart nur an Windows-Servern.
            may_control=system.os_family == "windows",
            # Seit 3.62.0: gepflegte Abhängigkeiten je Dienst und wie viele ihn brauchen.
            requirements=(
                ctx.autostart.store.requirements_for(system.id) if ctx.autostart is not None else {}
            ),
            needed_by=(
                {
                    key[1]: len(users)
                    for key, users in ctx.dependencies.graph().needed_by.items()
                    if key[0] == system.id
                }
                if ctx.dependencies is not None
                else {}
            ),
            # Automatischer Start: nur, wo das Portal selbst abfragt (Konto der Abfrage).
            autostart=(
                ctx.autostart.store.for_system(system.id)
                if ctx.autostart is not None
                and system.os_family == "windows"
                and system.inventory == INVENTORY_AUTO
                and settings.inventory.enabled
                else None
            ),
            # Seit 3.51.0: Überwachung je Dienst und Aufgabe abwählbar (watch.py).
            unwatched=ctx.watch.for_system(system.id) if ctx.watch else Unwatched(),
            watchable_services={s.name for s in all_services if watchable(s)},
            tasks=tasks,
            restarts=repository.restart_events(system_id=system.id).get(system.id, []),
            restart_days=RESTART_DAYS,
            iis=iis,
            # Seit 3.59.0: bereitgestellte Updates aus dem SCCM-Client.
            updates=repository.pending_updates(system.id) if system.updates_reported else [],
            missing_patches=(
                repository.missing_patches(system.id) if system.patches_reported else []
            ),
            support_ended=SUPPORT_ENDED,
            support_ending=SUPPORT_ENDING,
            support_source=SUPPORT_SOURCE,
            support_warn_days=settings.systems_checks.support_warn_days,
            defender_signature_days=settings.systems_checks.defender_signature_days,
            service_query=service_query,
            disk_samples=repository.disk_samples(system.id),
            health=condition,
            forecast_warn_days=settings.systems_forecast_warn_days,
            disk_full_percent=DISK_FULL_PERCENT,
            inventory_enabled=settings.inventory.enabled,
            reason_titles=REASON_TITLES,
            # Seit 2.16.0: Weg der letzten Abfrage, bei SSH der gemerkte Hostschlüssel.
            inventory_method=METHOD_TITLES.get(inventory.methods().get(system.id, ""), ""),
            host_key=(
                inventory.host_key(system.name)
                if inventory.methods().get(system.id) == METHOD_SSH or system.os_family == "linux"
                else None
            ),
        )

    return router
