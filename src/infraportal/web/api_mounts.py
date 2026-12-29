"""Was die Anwendungen zur API für Skripte beitragen: ihre Router und ihre Kennzahlen.

Seit 3.71.0 steht hier, was bis dahin ``infraportal.api.create_api`` selbst
zusammensetzte. ``api.py`` kennt damit keine Anwendung mehr: Es bekommt eine geordnete Liste von
Einhängepunkten und die Lieferanten für ``/overview``.

**Die Reihenfolge in ``api_mounts`` ist die Reihenfolge auf der Seite ``/api``.** Ein Router einer
Anwendung, die nicht läuft, fehlt in der Liste. ``tests/kern/test_api_aufbau.py`` hält beides
fest.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Request

from ..adperm.api import create_read_router as create_ad_read_router
from ..adperm.repository import AdRepository
from ..api import ApiMount, OpenMount, OverviewSource
from ..certificates.api import CertificateReader
from ..certificates.api import create_read_router as create_certificates_read_router
from ..certificates.api import create_router as create_certificates_router
from ..config import (
    AD_APP,
    CERTIFICATES_APP,
    FIREWALL_APP,
    LICENSES_APP,
    MONITORING_APP,
    SAP_APP,
    SOFTWARE_APP,
    SYSTEMS_APP,
    VULNERABILITIES_APP,
    Settings,
)
from ..db import Database
from ..firewall.api import create_read_router as create_firewall_read_router
from ..firewall.api import create_router as create_firewall_router
from ..firewall.repository import Repository as FirewallRepository
from ..licenses.api import create_write_router as create_licenses_write_router
from ..monitoring import grafana_login
from ..monitoring.api import create_heartbeat_router, create_push_read_router, create_push_router
from ..monitoring.external import ExternalProbes, clean_collector
from ..sap.api import create_read_router as create_sap_read_router
from ..sap.api import create_write_router as create_sap_write_router
from ..software.api import create_read_router as create_software_read_router
from ..software.repository import SoftwareRepository
from ..suggestions import SuggestionStore
from ..systems.api import CollectorHook, health_items
from ..systems.api import create_read_router as create_systems_read_router
from ..systems.api import create_write_router as create_systems_write_router
from ..vulnerabilities.api import create_read_router as create_vulnerability_read_router
from .apps import Apps

if TYPE_CHECKING:
    from ..systems.web.common import ListView

MONITOR_PROBLEMS = frozenset({"other", "unknown", "unreachable"})


def api_mounts(
    settings: Settings,
    apps: Apps,
    suggestion_store: SuggestionStore,
    certificate_reader: CertificateReader,
) -> list[ApiMount]:
    """Die Router der eingeschalteten Anwendungen, in der Reihenfolge der Seite ``/api``."""
    mounts: list[ApiMount] = []

    def add(app_id: str, tag: str, router: APIRouter, *, write: bool) -> None:
        mounts.append(ApiMount(router=router, prefix=f"/{app_id}", tag=tag, write=write))

    if apps.certificates is not None:
        tag = "Zertifikatsinventar"
        tickets = apps.certificates.state.tickets
        add(CERTIFICATES_APP, tag, create_certificates_router(tickets), write=True)
        add(
            CERTIFICATES_APP,
            tag,
            create_certificates_read_router(certificate_reader),
            write=False,
        )
    if apps.firewall is not None:
        tag = "Firewall-Management"
        add(FIREWALL_APP, tag, create_firewall_router(apps.firewall.state.tickets), write=True)
        add(FIREWALL_APP, tag, create_firewall_read_router(apps.firewall_repository), write=False)
    if apps.software is not None:
        add(
            SOFTWARE_APP,
            "Software",
            create_software_read_router(apps.software.state.repository),
            write=False,
        )
    if apps.vulnerabilities is not None:
        add(
            VULNERABILITIES_APP,
            "Schwachstellen",
            create_vulnerability_read_router(
                apps.vulnerabilities.state.repository, settings.vulnerabilities
            ),
            write=False,
        )
    if apps.sap is not None:
        # Seit 3.13.0: Berichte des Skripts hana-abfrage.py und der Stand zum Lesen.
        sap = apps.sap.state.repository
        add(SAP_APP, "SAP", create_sap_write_router(sap, settings.sap), write=True)
        add(SAP_APP, "SAP", create_sap_read_router(sap, settings.sap), write=False)
    if apps.licenses is not None:
        # Seit 3.42.0: Lizenzzahlen, die ein Skript meldet.
        add(
            LICENSES_APP,
            "Lizenzen und Zugänge",
            create_licenses_write_router(
                apps.licenses.state.repository,
                apps.licenses.state.audit,
                # Seit 3.46.0: Mandant der Meldung → Eintrag der Vorschlagsliste.
                lambda: suggestion_store.for_forms().get("tenants", []),
            ),
            write=True,
        )
    if apps.monitoring is not None:
        # Seit 3.42.0: Push-Prüfungen der Anwendung Monitoring.
        push_database = Database(settings.database_path)
        add(MONITORING_APP, "Monitoring", create_push_router(push_database, settings), write=True)
        add(
            MONITORING_APP,
            "Monitoring",
            create_push_read_router(push_database, settings),
            write=False,
        )
    if apps.adperm is not None:
        add(
            AD_APP,
            "AD-Berechtigungen",
            create_ad_read_router(apps.adperm.state.repository, settings.ad.order_late_hours),
            write=False,
        )
    if apps.systems is not None:
        tag = "Server / Systeme"
        systems = apps.systems.state.repository
        add(
            SYSTEMS_APP,
            tag,
            create_systems_write_router(
                systems,
                settings.systems_history_days,
                settings.dns_search_suffixes,
                # Seit 3.10.0: Die Meldung nennt ihren Zulieferer, auch ohne die Anwendung
                # Monitoring; die Regeln dazu liegen dort, nicht in Server / Systeme.
                collectors=CollectorHook(
                    clean=clean_collector, assign=ExternalProbes(systems.database).assign
                ),
            ),
            write=True,
        )
        if apps.monitoring is not None:
            # Seit 3.10.0: Prüfaufträge und Ergebnisse der Zulieferer (Modus „extern“).
            add(SYSTEMS_APP, tag, create_heartbeat_router(systems.database, settings), write=True)
        add(
            SYSTEMS_APP,
            tag,
            create_systems_read_router(systems, apps.systems.state.list_view, settings.base_url),
            write=False,
        )
    return mounts


def open_mounts(settings: Settings, client_ip: Callable[[Request], str]) -> list[OpenMount]:
    """Router mit eigener Anmeldung je Aufruf, nicht mit dem Token der API."""
    if not settings.monitoring.grafana:
        return []
    # Seit 3.38.0: Token und Benutzerdaten für die Anmeldung des mitgelieferten Grafana
    # (Client-Secret bzw. Zugriffstoken). Falsche Client-Secrets zählen auf
    # dieselbe Drosselung wie falsche Tokens, deshalb bekommt der Router die der API.
    return [
        OpenMount(
            prefix=f"/{MONITORING_APP}/grafana",
            build=lambda throttle: grafana_login.create_router(
                settings.monitoring, throttle=throttle, client_ip=client_ip
            ),
        )
    ]


def _certificates(reader: CertificateReader) -> OverviewSource:
    def read(now: datetime) -> dict[str, Any]:
        certificates = reader.list(None, False)
        states = Counter(c.state for c in certificates)
        values: dict[str, Any] = {
            "certificates": len(certificates),
            "certificates_expired": states["expired"],
            "certificates_critical": states["critical"],
            "certificates_warning": states["warning"],
            "certificates_ok": states["ok"],
        }
        targets = reader.monitor_targets()
        if targets is not None:
            problems = sum(1 for t in targets if t.status in MONITOR_PROBLEMS)
            values.update(monitor_targets=len(targets), monitor_problems=problems)
        return values

    return read


def _systems(list_view: Callable[[], ListView]) -> OverviewSource:
    def read(now: datetime) -> dict[str, Any]:
        view = list_view()
        rows = health_items(view, now, None)
        return {
            "systems": len(rows),
            "systems_with_data": sum(1 for r in rows if r.has_report),
            "systems_attention": sum(1 for r in rows if r.attention),
            "systems_patch_missing": len(view.missing_ids),
            "systems_reboot_pending": len(view.reboot_ids),
            "systems_disk_full": len(view.full_ids),
            "systems_disk_filling": len(view.filling_ids),
            "systems_inventory_failed": len(view.failed_ids),
            "systems_stale": sum(1 for r in rows if r.stale),
            "systems_service_stopped": sum(1 for r in rows if r.service_stopped),
            "systems_support_end": sum(1 for r in rows if r.support_flag),
            "systems_cert_expiring": sum(1 for r in rows if r.cert_expiring),
            "systems_task_failed": sum(1 for r in rows if r.task_failed),
            "systems_unexpected_restart": sum(1 for r in rows if r.unexpected_restarts),
            "systems_defender": sum(1 for r in rows if r.defender_problem),
        }

    return read


def _software(repository: SoftwareRepository) -> OverviewSource:
    def read(now: datetime) -> dict[str, Any]:
        return {
            "software_products": len(repository.list_products()),
            "software_updates": len(repository.updates()),
        }

    return read


def _firewall(repository: FirewallRepository) -> OverviewSource:
    def read(now: datetime) -> dict[str, Any]:
        servers = repository.list_servers()
        return {
            "firewall_servers": len(servers),
            "firewall_rules": sum(s.rule_count for s in servers),
        }

    return read


def _ad_orders(repository: AdRepository) -> OverviewSource:
    def read(now: datetime) -> dict[str, Any]:
        since = now - timedelta(days=30)
        return {
            "ad_orders_30d": sum(
                1 for order in repository.orders(limit=5000) if order.created_at >= since
            )
        }

    return read


def overview_sources(apps: Apps, certificate_reader: CertificateReader) -> list[OverviewSource]:
    """Kennzahlen für ``/overview`` je eingeschalteter Anwendung, in der Reihenfolge der Felder."""
    sources: list[OverviewSource] = []
    if apps.certificates is not None:
        sources.append(_certificates(certificate_reader))
    if apps.systems is not None:
        sources.append(_systems(apps.systems.state.list_view))
    if apps.software is not None:
        sources.append(_software(apps.software.state.repository))
    if apps.firewall is not None:
        sources.append(_firewall(apps.firewall_repository))
    if apps.adperm is not None:
        sources.append(_ad_orders(apps.adperm.state.repository))
    return sources
