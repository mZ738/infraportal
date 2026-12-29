"""Verbindet die Server-Akte mit Schwachstellen und Firewall-Management.

Die Seite eines Servers (``systems/web/detail.py``) zeigt in eigenen Reitern, was andere
Anwendungen zu diesem Server wissen. Die Anwendungen dürfen einander nicht importieren
(``pyproject.toml``, Vertrag „anwendungen“): Dieses Modul der Oberfläche gibt Server / Systeme
die Rückrufe dafür. Gelesen wird nur; jede Abfrage läuft über ``Database.connect`` und zeigt
einem auf Sachgebiete Eingeschränkten deshalb dasselbe wie die Anwendung selbst.

Lizenzen und Zugänge (``licenses_for_system``) und die SAP-Systeme (``saphosts.links``) kennt
Server / Systeme schon; sie brauchen keinen eigenen Rückruf.
"""

from __future__ import annotations

from functools import partial

from ..config import FIREWALL_APP, VULNERABILITIES_APP, Settings
from ..db import Database
from ..firewall import connections as firewall_connections
from ..firewall.models import RuleMatch, RuleRecord
from ..firewall.repository import Repository as FirewallRepository
from ..systems.connections import ConnectionSources
from ..systems.repositories import SystemRepository
from ..systems.web.context import AkteSources
from ..vulnerabilities.repository import STATE_OPEN, Finding, HostRow, VulnerabilityRepository
from .maturity_bridge import maturity_sources


def server_akte(
    settings: Settings,
    database: Database,
    systems: SystemRepository,
    firewall: FirewallRepository,
) -> AkteSources:
    """Rückrufe je eingeschalteter Anwendung; eine ausgeschaltete bekommt keinen Reiter."""
    vulnerabilities = VulnerabilityRepository(database)

    def findings(system_id: int, limit: int) -> tuple[list[Finding], list[HostRow]]:
        """Offene Funde des Systems und die Rechner des Scanners, die ihm zugeordnet sind.

        Die Zuordnung ist die der Anwendung selbst: ``vuln_hosts.system_id``, gesetzt beim
        Abruf (``VulnerabilityRepository.system_index``)."""
        found = vulnerabilities.findings(
            settings.vulnerabilities, state=STATE_OPEN, system_id=system_id, limit=limit
        )
        hosts = [host for host in vulnerabilities.hosts() if host.system_id == system_id]
        return found, hosts

    def rules(system_id: int) -> tuple[int, list[RuleRecord]] | None:
        """Regeln des Servers, der zu dem System gehört (``servers.system_id``)."""
        server_id = systems.system_server_id(system_id)
        if server_id is None:
            return None
        return server_id, firewall.list_rules(server_id)

    def referencing(system_id: int) -> list[tuple[RuleMatch, int | None]]:
        """Regeln anderer Server, deren Gegenstück genau eine Adresse dieses Servers ist.

        Dieselbe Abfrage wie die Seite des Servers im Firewall-Management
        (``rules_referencing``, erste Liste); Regeln über ein Netz, das die Adresse nur
        enthält, bleiben dort. Zu jeder Regel die Nummer des Systems ihres Servers für den
        Link in dessen Akte: ``server_ids`` liest über dieselbe eingeschränkte Verbindung,
        nennt also nur Systeme, die der Benutzer sieht."""
        server_id = systems.system_server_id(system_id)
        server = firewall.get_server(server_id) if server_id is not None else None
        if server is None:
            return []
        direct, _ = firewall.rules_referencing(server)
        if not direct:
            return []
        system_of = {other: system for system, other in systems.server_ids().items()}
        return [(match, system_of.get(match.server.id)) for match in direct]

    firewall_on = settings.is_enabled(FIREWALL_APP)
    return AkteSources(
        vulnerabilities=findings if settings.is_enabled(VULNERABILITIES_APP) else None,
        firewall=rules if firewall_on else None,
        firewall_referencing=referencing if firewall_on else None,
        connections=ConnectionSources(
            read=partial(firewall_connections.read, database, firewall),
            has_rules=firewall_on,
            visible_rules=partial(firewall_connections.visible_rules, database),
        ),
        maturity=maturity_sources(settings, database),
    )
