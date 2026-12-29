"""Verbindet Automic mit Server / Systeme (die Server, zu denen ein Agent gehören kann) und mit
dem Monitoring (gemeldete Prüfungen, die mit einem Job gelöscht werden).

Seit 4.13.0. Im Namen eines Agenten steht der volle Name seines Servers
(``automic/agents.py``; wo, ist seit 5.0.0 eine Einstellung von Automic). Die Anwendungen
dürfen einander nicht importieren (``pyproject.toml``, Vertrag „anwendungen“): Dieses Modul
der Oberfläche gibt Automic die Server mit Person und
Vertretung. Gelesen wird nur; jede Abfrage läuft über ``Database.connect`` und liefert einem
auf Sachgebiete Eingeschränkten deshalb nur die Server seiner Sachgebiete. Die Messwerte
(``api_pages.py``) lesen ohne Anfrage eines Benutzers und bekommen alle.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import TypedDict

from starlette.requests import Request

from ..audit import AuditLog
from ..audit import note as audit_note
from ..automic.agents import AgentServer, ServerSource
from ..automic.reported import ReportedCheck
from ..config import MONITORING_APP, SYSTEMS_APP, Settings
from ..db import Database, utc_now
from ..monitoring.pushchecks import STATE_TITLES, PushCheckRepository
from ..repository import Session
from ..systems.owners import OwnerStore
from ..systems.repositories import SystemRepository

logger = logging.getLogger("infraportal.monitoring.web")


class AutomicLinks(TypedDict):
    servers: ServerSource | None
    reported: MonitoringChecks | None


def automic_links(
    settings: Settings, systems: SystemRepository, audit: AuditLog | None
) -> AutomicLinks:
    """Was Automic von den anderen Anwendungen bekommt, soweit sie eingeschaltet sind."""
    checks = MonitoringChecks(settings, systems.database, audit)
    return {
        "servers": agent_servers(settings, systems),
        "reported": checks if settings.is_enabled(MONITORING_APP) else None,
    }


class MonitoringChecks:
    """Gemeldete Prüfungen für das Löschen eines Jobs (``automic/reported.py``)."""

    def __init__(self, settings: Settings, database: Database, audit: AuditLog | None) -> None:
        self._repository = PushCheckRepository(database)
        self._minutes = settings.monitoring.push_interval_minutes
        self._audit = audit

    def all(self, session: Session) -> list[ReportedCheck]:
        """Nur mit der Rolle „Benutzer“ im Monitoring, wie auf dessen Seite."""
        user = session.user
        if not (user.can_use(MONITORING_APP) and user.within(MONITORING_APP).can_write):
            return []
        now = utc_now()
        return [
            ReportedCheck(check.id, check.name, STATE_TITLES[check.state(now, self._minutes)])
            for check in self._repository.all()
        ]

    def delete(self, request: Request, session: Session, check_ids: Iterable[int]) -> int:
        allowed = {check.id: check.name for check in self.all(session)}
        count = 0
        for check_id in check_ids:
            if check_id not in allowed or not self._repository.delete(check_id):
                continue
            count += 1
            action, name = "Gemeldete Prüfung löschen", allowed[check_id]
            logger.info("%s: %s von %s", action, name, session.user.username)
            audit_note(request, self._audit, session.user.username, action, target=name)
        return count


def agent_servers(settings: Settings, systems: SystemRepository) -> ServerSource | None:
    """Die Server für Automic; None, wenn Server / Systeme ausgeschaltet ist."""
    if not settings.is_enabled(SYSTEMS_APP):
        return None
    owners = OwnerStore(systems.database)

    def servers() -> list[AgentServer]:
        people = owners.all()
        found = []
        for system_id, name, fqdn in systems.names():
            person = people.get(system_id)
            found.append(
                AgentServer(
                    id=system_id,
                    name=name,
                    fqdn=fqdn,
                    owner=person.owner if person else "",
                    deputy=person.deputy if person else "",
                )
            )
        return found

    return servers
