"""Verbindet Automic mit Server / Systeme: die Server, zu denen ein Agent gehören kann.

Seit 4.13.0. Im Namen eines Agenten steht der volle Name seines Servers
(``automic/agents.py``; wo, ist seit 5.0.0 eine Einstellung von Automic). Die Anwendungen
dürfen einander nicht importieren (``pyproject.toml``, Vertrag „anwendungen“): Dieses Modul
der Oberfläche gibt Automic die Server mit Person und
Vertretung. Gelesen wird nur; jede Abfrage läuft über ``Database.connect`` und liefert einem
auf Sachgebiete Eingeschränkten deshalb nur die Server seiner Sachgebiete. Die Messwerte
(``api_pages.py``) lesen ohne Anfrage eines Benutzers und bekommen alle.
"""

from __future__ import annotations

from ..automic.agents import AgentServer, ServerSource
from ..config import SYSTEMS_APP, Settings
from ..systems.owners import OwnerStore
from ..systems.repositories import SystemRepository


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
