"""Verbindet Server / Systeme mit den Stammdaten der Server (seit 3.71.0).

Die Stammdaten eines Servers (Sachgebiet, Umgebung, Mandant, Adressen …) liegen in den Tabellen
des Firewall-Managements. Server / Systeme zeigt und bearbeitet sie, importiert das
Firewall-Management aber nicht: Dieses Modul der Oberfläche gibt ihr, was sie dafür braucht.
Das gilt auch, wenn die Anwendung Firewall-Management ausgeschaltet ist.

Seit 3.71.0 auch das Serverformular: Es gehört dem Firewall-Management;
``server_form`` setzt aus dem, was Server / Systeme nennt, dessen ``FormPlace`` zusammen.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from fastapi import APIRouter

from ..bulkedit import BulkField, Change, Item, Row
from ..config import Settings
from ..crosslinks import ServerRef
from ..firewall import bulk
from ..firewall.models import ServerRecord
from ..firewall.repository import Repository as FirewallRepository
from ..firewall.web import serverform
from ..firewall.web.context import server_gone
from ..followups import Gone
from ..suggestions import SuggestionStore
from ..systems.repositories import SystemRepository
from ..systems.web.context import ServerForm, ServerRow
from ..ui.kit import Note, ReadForm, Render


def server_of(
    systems: SystemRepository, firewall: FirewallRepository, system_id: int
) -> ServerRecord | None:
    """Angaben des Servers (Formular) zu einem System; None, solange es keine gibt."""
    server_id = systems.system_server_id(system_id)
    return firewall.get_server(server_id) if server_id is not None else None


def server_parts(
    systems: SystemRepository, firewall: FirewallRepository, system_id: int
) -> list[Gone]:
    """Was mit dem System gelöscht wird: seine Stammdaten, dann ihre Firewall-Regeln."""
    server = server_of(systems, firewall, system_id)
    return server_gone(server, firewall.list_rules(server.id)) if server is not None else []


def server_refs(firewall: FirewallRepository) -> list[ServerRef]:
    return [ServerRef(s.id, s.name, s.ip_addresses) for s in firewall.list_servers()]


def system_addresses(systems: SystemRepository, name: str) -> list[tuple[str, str]]:
    """(IP-Adresse, Netz) aus der letzten Meldung des Systems mit diesem Namen."""
    found = systems.find_by_name(name)
    return [(a.ip, a.network) for a in found.addresses] if found else []


class ServerBulk:
    """Sammelbearbeitung der Stammdaten für die Übersicht in Server / Systeme.

    Logik: firewall/bulk.py; erfüllt ``systems.web.context.ServerBulk``.
    """

    def __init__(self, firewall: FirewallRepository) -> None:
        self._firewall = firewall

    def fields(self, choices: Callable[[str], Sequence[str]]) -> tuple[BulkField, ...]:
        """Felder eines Servers, ohne das Feld der Client-Netze."""
        return bulk.server_fields(choices, client_nets=False)

    def server_ids_by_system(self) -> dict[int, int]:
        return self._firewall.server_ids_by_system()

    def list_servers(self) -> list[ServerRecord]:
        return self._firewall.list_servers()

    def item(self, change: Change, server: ServerRecord, name: str) -> Item:
        return bulk.server_item(change, server, name)

    def write(self, change: Change, rows: list[Row], servers: dict[int, ServerRecord]) -> None:
        bulk.write_servers(self._firewall.database, change, rows, servers)

    def check(self, change: Change) -> None:
        bulk.check(change)


def server_form(firewall: FirewallRepository, systems: SystemRepository) -> ServerForm:
    """Fabrik des Serverformulars für Server / Systeme (``systems.web.context.ServerForm``)."""

    def create(
        *,
        settings: Settings,
        suggestion_store: SuggestionStore,
        render: Render,
        read_form: ReadForm,
        note: Note,
        prefix: str,
        saved_url: Callable[[int, int | None, str, str, str], str],
        cancel_url: Callable[[ServerRow | None, int | None, str], str],
        system_fields: bool,
    ) -> APIRouter:
        return serverform.create_router(
            settings=settings,
            database_repository=firewall,
            systems=systems,
            suggestion_store=suggestion_store,
            render=render,
            read_form=read_form,
            note=note,
            place=serverform.FormPlace(
                prefix=prefix,
                saved_url=saved_url,
                cancel_url=cancel_url,
                system_fields=system_fields,
            ),
        )

    return create
