"""Die Anwendungen des Portals: anlegen und miteinander verbinden (einhängen: app_mounts.py)."""

from __future__ import annotations

from dataclasses import dataclass
from functools import partial

from fastapi import FastAPI

from ..adauth import AdLogin
from ..adcompare.web import create_app as create_adcompare_app
from ..adperm.repository import AdRepository
from ..adperm.web import create_app as create_ad_app
from ..adwatch.web import create_app as create_adwatch_app
from ..alertnotes import AlertNotes
from ..audit import AuditLog
from ..automic.web import create_app as create_automic_app
from ..certificates.repository import Repository as CertificateRepository
from ..certificates.web import create_app as create_certificates_app
from ..config import (
    AD_APP,
    ADCOMPARE_APP,
    ADWATCH_APP,
    AUTOMIC_APP,
    CERTIFICATES_APP,
    DOCS_APP,
    FIREWALL_APP,
    GIT_APP,
    LICENSES_APP,
    MONITORING_APP,
    REPORTS_APP,
    SAP_APP,
    SAPPACKAGES_APP,
    SOFTWARE_APP,
    SYSTEMS_APP,
    TASKS_APP,
    TICKETBOARD_APP,
    TICKETS_APP,
    VULNERABILITIES_APP,
    Settings,
)
from ..crosslinks import ServerRef
from ..db import Database
from ..devopsaccounts import DevopsAccounts, OwnTokenRequired
from ..devopsreminder import DevopsReminder
from ..docs.repository import DocRepository
from ..docs.web import create_app as create_docs_app
from ..firewall.queries import products_by_team
from ..firewall.repository import Repository as FirewallRepository
from ..firewall.web import create_app as create_firewall_app
from ..git.web import create_app as create_git_app
from ..integrations.azuredevops.client import WorkItemClient
from ..integrations.ldap.directory import LdapDirectory, SearchDirectory
from ..licenses.ad import ldap_searcher_factory
from ..licenses.repository import LicenseRepository
from ..licenses.web import create_app as create_licenses_app
from ..monitoring import reachability
from ..monitoring.alertmanager import ActiveAcks, AlertmanagerClient
from ..monitoring.web import create_app as create_monitoring_app
from ..notifications.store import users_with_receiver
from ..reports.web import create_app as create_reports_app
from ..repository import Repository
from ..sap.web import create_app as create_sap_app
from ..sappackages.web import create_app as create_sappackages_app
from ..software.web import create_app as create_software_app
from ..suggestions import SuggestionStore
from ..systems.repositories import SystemRepository
from ..systems.web import create_app as create_systems_app
from ..tasklinks import Backlinks
from ..tasks.repository import TaskRepository
from ..tasks.web import create_app as create_tasks_app
from ..ticketboard.web import create_app as create_ticketboard_app
from ..tickets.facts import TicketFactsCache
from ..tickets.web import create_app as create_tickets_app
from ..vulnerabilities.repository import VulnerabilityRepository
from ..vulnerabilities.web import create_app as create_vulnerabilities_app
from .akte_bridge import server_akte
from .automic_bridge import automic_links
from .connection_accounts import connection_accounts
from .devops_reminder import reminder_sender
from .doc_bridge import DocTaskBridge, doc_sender
from .followups import DeletionFollowups
from .git_bridge import account_check, git_sender
from .install_maintenance import install_maintenance
from .own_tickets import own_reader
from .server_bridge import ServerBulk, server_form, server_of, server_parts
from .task_notifications import task_sender
from .ticket_bridge import TaskTicketBridge
from .vuln_bridge import critical_announcer, event_notifier


@dataclass(frozen=True)
class Apps:
    """Die eingeschalteten Anwendungen (sonst None) und was andere von ihnen brauchen."""

    certificates: FastAPI | None
    firewall: FastAPI | None
    adperm: FastAPI | None
    systems: FastAPI | None
    software: FastAPI | None
    certificate_repository: CertificateRepository
    firewall_repository: FirewallRepository
    monitoring: FastAPI | None = None
    vulnerabilities: FastAPI | None = None
    sap: FastAPI | None = None
    tickets: FastAPI | None = None
    adcompare: FastAPI | None = None
    ticketboard: FastAPI | None = None
    adwatch: FastAPI | None = None
    reports: FastAPI | None = None
    automic: FastAPI | None = None
    licenses: FastAPI | None = None
    tasks: FastAPI | None = None
    docs: FastAPI | None = None
    git: FastAPI | None = None
    sappackages: FastAPI | None = None
    devops_reminder: DevopsReminder | None = None
    """Seit 4.3.0; nur mit Monitoring (persönliche Ziele)."""


def create_apps(
    settings: Settings,
    database: Database,
    repository: Repository,
    audit: AuditLog,
    suggestion_store: SuggestionStore,
    *,
    work_items: WorkItemClient | None,
    devops_accounts: DevopsAccounts | None = None,
    directory: SearchDirectory | None,
    ad_login: AdLogin | None = None,
) -> Apps:
    """Legt die eingeschalteten Anwendungen an. Querverweise bekommt eine Anwendung nur, wenn
    die andere auch läuft."""
    certificates_app: FastAPI | None = None
    firewall_app: FastAPI | None = None
    # Querverweise gibt es nur, wenn beide Anwendungen aktiv sind.
    both = settings.is_enabled(CERTIFICATES_APP) and settings.is_enabled(FIREWALL_APP)
    certificate_repository = CertificateRepository(database)
    firewall_repository = FirewallRepository(database)
    system_repository = SystemRepository(database)
    # Seit 3.47.0 (Aufgaben): „Aufgaben, die hierauf verweisen“ auf den Seiten der
    # Einträge und „Ticket aus einer Aufgabe“. Nur mit eingeschalteter Anwendung Aufgaben.
    task_repository = TaskRepository(database) if settings.is_enabled(TASKS_APP) else None
    # Seit 3.52.0 dazu „Dokumente, die hierauf verweisen“ (Anwendung Dokumentation).
    doc_repository = DocRepository(database) if settings.is_enabled(DOCS_APP) else None
    # Seit 3.57.0 immer da: Es zeigt auch #-Verweise in Notizen jeder Anwendung als Link und
    # findet Notizen und Quittierungen, die auf einen Eintrag verweisen.
    # Seit 3.63.0: Hinweise zu einem Alarm (geklärt, quittiert, angenommen) an seine Ziele. Die
    # Anwendungen melden, das Monitoring nimmt ab; ohne Monitoring geschieht nichts.
    alert_notes = AlertNotes()
    task_backlinks = Backlinks(
        task_repository.referring if task_repository else None,
        database,
        settings.is_enabled,
        documents=doc_repository.referring_any if doc_repository else None,
        acknowledged=(
            ActiveAcks(AlertmanagerClient(settings.monitoring.alertmanager_url, timeout=2.0))
            if settings.is_enabled(MONITORING_APP) and settings.monitoring.enabled
            else None
        ),
        app_titles={app.id: app.title for app in settings.apps},
    )
    # Seit 3.65.0: vor dem Löschen zeigen, was auf einen Eintrag verweist; danach Aufgaben für
    # die Zuständigen (followups.py). Ohne die Anwendung Aufgaben bleibt es beim Hinweis.
    followups = DeletionFollowups(
        database,
        task_repository,
        doc_repository,
        settings.is_enabled,
        settings.display_timezone,
        audit,
    )

    def ticket_client(user_id: int) -> WorkItemClient | None:
        """Zum Lesen: Zugang einer Person zu Azure DevOps, ohne eigenes Token der gemeinsame."""
        if work_items is None or devops_accounts is None:
            return work_items
        return devops_accounts.client_for(user_id, work_items)

    def ticket_writer(user_id: int) -> WorkItemClient | None:
        """Zum Anlegen: nur der Zugang mit dem eigenen Token der Person, sonst
        ``OwnTokenRequired``. Kein Rückfall auf das gemeinsame Token."""
        if work_items is None:
            return None
        if devops_accounts is None:
            raise OwnTokenRequired
        return devops_accounts.own_client(user_id, work_items)

    def has_pat(user_id: int) -> bool:
        return devops_accounts is not None and devops_accounts.has(user_id)

    def system_addresses(name: str) -> list[tuple[str, str]]:
        """(IP-Adresse, Netz) aus der letzten Meldung des Systems mit diesem Namen."""
        found = system_repository.find_by_name(name)
        return [(a.ip, a.network) for a in found.addresses] if found else []

    def system_fqdns() -> list[str]:
        return sorted({s.fqdn for s in system_repository.list_systems() if "." in s.fqdn})

    def firewall_server_refs() -> list[ServerRef]:
        return [
            ServerRef(server.id, server.name, server.ip_addresses)
            for server in firewall_repository.list_servers()
        ]

    if settings.is_enabled(CERTIFICATES_APP):
        certificates_app = create_certificates_app(
            settings,
            database,
            suggestion_store,
            firewall_server=firewall_repository.server_summary if both else None,
            firewall_servers=firewall_server_refs if both else None,
            system_fqdns=system_fqdns if settings.is_enabled(SYSTEMS_APP) else None,
            server_form=(
                f"/{SYSTEMS_APP}"
                if settings.is_enabled(SYSTEMS_APP)
                else f"/{FIREWALL_APP}"
                if settings.is_enabled(FIREWALL_APP)
                else ""
            ),
            work_items=work_items,
            ticket_client=ticket_writer,
            has_pat=has_pat,
            audit=audit,
            task_backlinks=task_backlinks,
            followups=followups,
        )
    if settings.is_enabled(FIREWALL_APP):
        firewall_app = create_firewall_app(
            settings,
            database,
            suggestion_store,
            certificate_count=certificate_repository.count_active_by_system if both else None,
            work_items=work_items,
            ticket_client=ticket_writer,
            has_pat=has_pat,
            system_addresses=system_addresses if settings.is_enabled(SYSTEMS_APP) else None,
            # Seit 2.5.0 liegt das Serverformular in Server / Systeme, sofern diese läuft.
            server_form=f"/{SYSTEMS_APP}" if settings.is_enabled(SYSTEMS_APP) else "",
            # Läuft das Zertifikatsinventar, laufen hier beide Anwendungen.
            monitor_views=(
                certificates_app.state.monitor.views
                if certificates_app is not None and settings.certificates.monitoring.enabled
                else None
            ),
            audit=audit,
            task_backlinks=task_backlinks,
            followups=followups,
        )
    ad_app: FastAPI | None = None
    if settings.is_enabled(AD_APP):
        ad_app = create_ad_app(
            settings,
            database,
            ad_account=repository.ad_account,
            directory=directory,
            suggestion_store=suggestion_store,
            audit=audit,
            task_backlinks=task_backlinks,
        )

    software_app: FastAPI | None = None
    if settings.is_enabled(SOFTWARE_APP):
        software_app = create_software_app(
            settings,
            database,
            audit=audit,
            task_backlinks=task_backlinks,
            followups=followups,
            maintenance=install_maintenance(settings, database, audit),
        )

    systems_app: FastAPI | None = None
    if settings.is_enabled(SYSTEMS_APP):
        systems_app = create_systems_app(
            settings,
            database,
            # Stammdaten der Server: Angaben, Sammelbearbeitung und Formular. Immer, auch
            # wenn das Firewall-Management ausgeschaltet ist (server_bridge.py).
            server_of=partial(server_of, system_repository, firewall_repository),
            server_bulk=ServerBulk(firewall_repository),
            server_form=server_form(firewall_repository, system_repository),
            server_parts=partial(server_parts, system_repository, firewall_repository),
            firewall_server_id=(
                firewall_repository.find_server_id_by_name if firewall_app is not None else None
            ),
            certificate_count=(
                certificate_repository.count_active_by_system
                if certificates_app is not None
                else None
            ),
            monitor_views=(
                certificates_app.state.monitor.views
                if certificates_app is not None and settings.certificates.monitoring.enabled
                else None
            ),
            software_updates=(
                software_app.state.repository.updates_for_system
                if software_app is not None
                else None
            ),
            vulnerability_counts=(
                VulnerabilityRepository(database).counts_by_system
                if settings.is_enabled(VULNERABILITIES_APP)
                else None
            ),
            # Seit 3.41.0: Lizenzen und Zugänge des Servers.
            licenses_for_system=(
                LicenseRepository(database).for_system
                if settings.is_enabled(LICENSES_APP)
                else None
            ),
            # Seit 3.9.0: Erreichbarkeit und Wartungsfenster des Servers aus dem Monitoring.
            reachability=(
                partial(reachability.for_system, database, settings)
                if settings.is_enabled(MONITORING_APP)
                else None
            ),
            task_backlinks=task_backlinks,
            audit=audit,
            suggestion_store=suggestion_store,
            alert_notes=alert_notes,
            followups=followups,
            akte=server_akte(settings, database, system_repository, firewall_repository),
        )

    monitoring_app: FastAPI | None = None
    if settings.is_enabled(MONITORING_APP):
        monitoring_app = create_monitoring_app(
            settings,
            database,
            audit=audit,
            task_backlinks=task_backlinks,
            alert_notes=alert_notes,
        )

    vulnerabilities_app: FastAPI | None = None
    if settings.is_enabled(VULNERABILITIES_APP):
        vulnerabilities_app = create_vulnerabilities_app(
            settings,
            database,
            audit=audit,
            task_backlinks=task_backlinks,
            # Seit 3.72.0: Alarm „neuer kritischer Fund“ an die Abonnements des Bereichs
            # „Schwachstellen“; Ziele und Abonnements gibt es nur mit Monitoring.
            announce=(
                critical_announcer(
                    settings.base_url or "", event_notifier(settings, monitoring_app.state.service)
                )
                if monitoring_app is not None
                else None
            ),
        )

    sap_app: FastAPI | None = None
    if settings.is_enabled(SAP_APP):
        sap_app = create_sap_app(
            settings,
            database,
            audit=audit,
            server_refs=(
                (lambda: [(s.id, s.name, s.fqdn) for s in system_repository.list_systems()])
                if systems_app is not None
                else None
            ),
            task_backlinks=task_backlinks,
            followups=followups,
        )

    ticket_bridge = TaskTicketBridge(settings, database, task_repository)
    tickets_app: FastAPI | None = None
    if settings.is_enabled(TICKETS_APP):
        tickets_app = create_tickets_app(
            settings,
            database,
            # Die Tickets-App liest auch; ein Client, der nur anlegen kann, reicht ihr nicht.
            client=work_items if hasattr(work_items, "work_items") else None,  # type: ignore[arg-type]
            tenants=lambda: suggestion_store.for_forms().get("tenants", []),
            audit=audit,
            teams=lambda: suggestion_store.for_forms().get("team", []),
            task_title=ticket_bridge.title if task_repository else None,
            task_ticketed=ticket_bridge.ticketed if task_repository else None,
            people=repository.azdo_people,
            ticket_client=ticket_client,  # type: ignore[arg-type]
            ticket_writer=ticket_writer,  # type: ignore[arg-type]
            has_pat=devops_accounts.has if devops_accounts is not None else None,
            pat_notice=devops_accounts.notice if devops_accounts is not None else None,
        )

    adcompare_app: FastAPI | None = None
    if settings.is_enabled(ADCOMPARE_APP):

        def ad_domains() -> list[tuple[str, str]]:
            """Domänen zur Auswahl mit Beschriftung: zuerst die Mandanten der AD-Berechtigungen
            (auswählen statt eintippen), dazu die Domänen der
            AD-Anmeldung und die des Dienstkontos."""
            found = [(tenant.domain, tenant.name) for tenant in AdRepository(database).tenants()]
            found += [(domain, "") for domain in settings.ad_login.domains]
            bind = settings.ad.bind_user or ""
            if "@" in bind:
                found.append((bind.rsplit("@", 1)[1], ""))
            return found

        adcompare_app = create_adcompare_app(
            settings,
            directory=directory,
            domains=ad_domains,
            audit=audit,
            database=database,
            work_items=work_items,
            ticket_client=ticket_writer,
            has_pat=has_pat,
        )

    ticketboard_app: FastAPI | None = None
    if settings.is_enabled(TICKETBOARD_APP):
        ticketboard_app = create_ticketboard_app(
            settings,
            database,
            # Braucht den lesenden Client (Abfragen); ein Client, der nur anlegt, reicht nicht.
            client=work_items if hasattr(work_items, "query_ids") else None,  # type: ignore[arg-type]
            audit=audit,
        )

    adwatch_app: FastAPI | None = None
    if settings.is_enabled(ADWATCH_APP):
        # Wie AD-Vergleich: das Verzeichnis der Tests oder, mit eingerichtetem Zugang, das AD.
        watch_directory = directory or (
            LdapDirectory(settings.ad) if settings.ad.configured else None
        )
        adwatch_app = create_adwatch_app(
            settings,
            database,
            directory=watch_directory if hasattr(watch_directory, "find_group") else None,  # type: ignore[arg-type]
            audit=audit,
            alert_notes=alert_notes,
            task_backlinks=task_backlinks,
        )

    automic_app: FastAPI | None = None
    if settings.is_enabled(AUTOMIC_APP):
        links = automic_links(settings, system_repository, audit)
        automic_app = create_automic_app(
            settings, database, audit=audit, alert_notes=alert_notes, **links
        )

    licenses_app: FastAPI | None = None
    if settings.is_enabled(LICENSES_APP):
        # Seit 3.41.0. Dienstkonten liest die Anwendung mit dem AD-Zugang des Portals, das PAT
        # über die Azure-DevOps-Anbindung; ohne beide pflegt man nur von Hand.
        licenses_app = create_licenses_app(
            settings,
            database,
            audit=audit,
            searchers=(
                ldap_searcher_factory(LdapDirectory(settings.ad))
                if settings.ad.configured
                else None
            ),
            azure_devops=settings.azure_devops,
            # Auch die AD-Konten der Anbindungen des Portals.
            connections=connection_accounts(settings),
            home_domains=tuple(
                [settings.ad.bind_user.rsplit("@", 1)[1].lower()]
                if settings.ad.bind_user and "@" in settings.ad.bind_user
                else []
            ),
            team_choices=lambda: suggestion_store.for_forms().get("team", []),
            tenant_choices=lambda: suggestion_store.for_forms().get("tenants", []),
            task_backlinks=task_backlinks,
            followups=followups,
        )

    tasks_app: FastAPI | None = None
    if settings.is_enabled(TASKS_APP):
        # Seit 3.55.0: Typ, Status, Mandant und Zuweisung der Tickets einer Aufgabe, beim
        # Öffnen aus Azure DevOps gelesen. Wie bei Tickets reicht ein Client, der nur anlegt, nicht.
        ticket_facts = (
            TicketFactsCache(
                work_items,  # type: ignore[arg-type]
                lambda: suggestion_store.for_forms().get("tenants", []),
            )
            if hasattr(work_items, "work_items")
            else None
        )
        # Seit 3.47.0. Benachrichtigungen gehen an das Standardziel der Person unter
        # Mein Konto; die persönlichen Ziele gibt es nur mit Monitoring, sonst geht nichts raus.
        tasks_app = create_tasks_app(
            settings,
            database,
            audit=audit,
            team_choices=lambda: suggestion_store.for_forms().get("team", []),
            tenant_choices=lambda: suggestion_store.for_forms().get("tenants", []),
            channel_users=lambda: users_with_receiver(database),
            notifications_on=settings.is_enabled(MONITORING_APP),
            send=(
                task_sender(settings, monitoring_app.state.service.user_receivers)
                if monitoring_app is not None
                else None
            ),
            tickets_of=ticket_bridge.tickets_of,
            ticket_url=ticket_bridge.url,
            ticket_facts=ticket_facts,
            task_backlinks=task_backlinks,
            # Eigene Tickets auf „Meine Aufgaben“: nur mit dem Token der Person selbst.
            own_ticket_source=own_reader(work_items, devops_accounts, database, settings),
        )
        # Nachrichten an die Zuständigen der Aufgaben nach dem Löschen, wie bei Zuweisungen.
        followups.notifier = tasks_app.state.daily

    # Seit 3.52.0: Ordner und Dokumente auf einer Freigabe.
    docs_app = (
        create_docs_app(
            settings,
            database,
            # Produkte der Server für die Seiten je Produkt; die Tabelle gibt es auch, wenn das
            # Firewall-Management ausgeschaltet ist.
            server_products=lambda: products_by_team(database),
            audit=audit,
            task_backlinks=task_backlinks,
            # Seit 3.52.0: Aufgabe zur fälligen Prüfung; nur mit der Anwendung Aufgaben.
            task_bridge=DocTaskBridge(task_repository, audit) if task_repository else None,
            # Nachrichten an Beobachter und Zuständige; nur mit Monitoring (Standardziel).
            send=(
                doc_sender(settings, monitoring_app.state.service.user_receivers)
                if monitoring_app is not None
                else None
            ),
            followups=followups,
        )
        if settings.is_enabled(DOCS_APP)
        else None
    )

    # Seit 3.53.0: Repositories im Datenordner, im Browser und per git
    git_app = (
        create_git_app(
            settings,
            database,
            audit=audit,
            send=(
                git_sender(settings, monitoring_app.state.service.user_receivers)
                if monitoring_app is not None
                else None
            ),
            user_of=repository.active_user,
            account_ok=account_check(settings, ad_login, repository),
            task_backlinks=task_backlinks,
            followups=followups,
        )
        if settings.is_enabled(GIT_APP)
        else None
    )

    # Seit 4.1.0: Checklisten für SAP Support Packages (docs/sap-packages.md).
    sappackages_app = (
        create_sappackages_app(
            settings,
            database,
            audit=audit,
            tenant_choices=lambda: suggestion_store.for_forms().get("tenants", []),
            system_choices=lambda: suggestion_store.for_forms().get("sap_system", []),
            ticket_url=ticket_bridge.url,
            task_backlinks=task_backlinks,
        )
        if settings.is_enabled(SAPPACKAGES_APP)
        else None
    )

    # Seit 4.3.0: Erinnerung an den Ablauf der eigenen Zugriffstoken (devopsreminder.py).
    devops_reminder = (
        DevopsReminder(
            database,
            settings.display_timezone,
            reminder_sender(settings, monitoring_app.state.service.user_receivers),
        )
        if monitoring_app is not None and work_items is not None
        else None
    )
    return Apps(
        devops_reminder=devops_reminder,
        sappackages=sappackages_app,
        docs=docs_app,
        git=git_app,
        tasks=tasks_app,
        automic=automic_app,
        licenses=licenses_app,
        reports=create_reports_app(settings, database)
        if settings.is_enabled(REPORTS_APP)
        else None,
        adcompare=adcompare_app,
        adwatch=adwatch_app,
        ticketboard=ticketboard_app,
        monitoring=monitoring_app,
        sap=sap_app,
        tickets=tickets_app,
        vulnerabilities=vulnerabilities_app,
        certificates=certificates_app,
        firewall=firewall_app,
        adperm=ad_app,
        systems=systems_app,
        software=software_app,
        certificate_repository=certificate_repository,
        firewall_repository=firewall_repository,
    )
