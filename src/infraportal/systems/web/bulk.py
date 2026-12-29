"""Server / Systeme: Sammelbearbeitung der Übersicht (seit 3.46.0, Stufe 3).

Die Felder eines Servers (Sachgebiet, Umgebung, Mandant, Anwendungen, Produkte, Netz und VLAN)
stehen in den Stammdaten des Firewall-Managements (``servers``); Logik: firewall/bulk.py,
übergeben von der Oberfläche (``context.ServerBulk``). Ein System ohne Stammdaten (nur
gemeldet, noch nie bearbeitet) hat diese Felder nicht und wird übersprungen.

Seit 4.13.0 dazu „Verantwortlich“ und „Vertretung“. Sie hängen am System (``owners.py``), nicht
an den Stammdaten, und gehen deshalb auch für ein System ohne Stammdaten. Der Wert ist der Name
der Person, wie ihn die Vorschlagsliste nennt, oder ihr Benutzername. Leer entfernt die
Vertretung; die verantwortliche Person ist Pflicht und lässt sich nur ersetzen.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from typing import cast

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from ... import bulkedit
from ...bulkedit import BulkField, BulkList, Change, Item, Row
from ...fielderrors import FormError
from ...ui.kit import SessionDep
from ..models import SystemRecord
from ..owners import OWNER_REQUIRED, Owners, OwnerStore
from .common import PREFIX
from .context import ServerBulk, ServerRow, SystemsContext
from .lists import mine_ids, only_mine, with_tenant
from .rating import in_band, ratings_of, valid_band

logger = logging.getLogger(__name__)

FILTERS = ("q", "status", "tenant", "mine", "band", "sort", "dir")
NO_RECORD = "ohne Stammdaten (Bearbeiten: IP-Adresse eintragen)"
RESP_OWNER = "resp_owner"
RESP_DEPUTY = "resp_deputy"
OWNER_KEYS = (RESP_OWNER, RESP_DEPUTY)
UNKNOWN_PERSON = (
    "Diese Person gibt es nicht, oder sie darf keine Server sehen."
    " Bitte einen Namen aus der Vorschlagsliste wählen"
)


def owner_fields(store: OwnerStore) -> tuple[BulkField, ...]:
    """Die beiden Felder der Verantwortlichen; Vorschläge: wer Server sehen darf."""

    def names() -> list[str]:
        return [label for _, label in store.people()]

    return (
        BulkField(
            RESP_OWNER,
            "Verantwortlich",
            choices=names,
            hint="Name aus der Vorschlagsliste; ersetzen geht, entfernen nicht",
        ),
        BulkField(
            RESP_DEPUTY,
            "Vertretung",
            choices=names,
            hint="Name aus der Vorschlagsliste; leer entfernt die Vertretung",
        ),
    )


def fields[S: ServerRow](
    servers: ServerBulk[S], choices: Callable[[str], Sequence[str]], store: OwnerStore
) -> tuple[BulkField, ...]:
    """Alle Felder der Leiste: Stammdaten des Servers, dann die Verantwortlichen."""
    return (*servers.fields(choices), *owner_fields(store))


def owner_item(
    change: Change,
    system: SystemRecord,
    person: tuple[int, str] | None,
    visible: set[int],
    current: Owners,
) -> Item:
    """Ein Server der Auswahl für „Verantwortlich“ oder „Vertretung“."""
    is_owner = change.field.key == RESP_OWNER
    old = current.owner if is_owner else current.deputy
    old_id = current.owner_id if is_owner else current.deputy_id
    if person is None:
        # Nur die Vertretung: Die Person ist Pflicht (check weist ein leeres Feld ab).
        return Item(system.id, system.name, old, new="")
    uid, label = person
    if system.id not in visible:
        return Item(system.id, system.name, old, f"{label} darf den Server nicht sehen")
    if is_owner and current.deputy_id == uid:
        return Item(system.id, system.name, old, f"{label} ist hier die Vertretung")
    if not is_owner and current.owner_id is None:
        return Item(system.id, system.name, old, "ohne verantwortliche Person")
    if not is_owner and current.owner_id == uid:
        return Item(system.id, system.name, old, f"{label} ist hier verantwortlich")
    # Dieselbe Person: nichts zu ändern, auch wenn der Name hier den Benutzernamen mitträgt.
    return Item(system.id, system.name, old, new=old if old_id == uid else label)


def create_router[S: ServerRow](
    ctx: SystemsContext,
    servers: ServerBulk[S],
    choices: Callable[[str], Sequence[str]],
) -> APIRouter:
    router = APIRouter()
    store = OwnerStore(ctx.repository.database)

    def target(user_id: int, username: str) -> BulkList:
        records: dict[int, S] = {}
        server_ids: dict[int, int] = {}
        prepared: dict[str, tuple[tuple[int, str] | None, set[int], dict[int, Owners]]] = {}

        def owners_of(change: Change) -> tuple[tuple[int, str] | None, set[int], dict[int, Owners]]:
            """Person, die Systeme, die sie sieht, und der Stand aller Systeme; je Änderung
            einmal gelesen."""
            if change.signature not in prepared:
                person = store.find_person(change.value) if change.value else None
                visible = store.visible_systems(person[0]) if person else set()
                prepared[change.signature] = (person, visible, store.all())
            return prepared[change.signature]

        def check(change: Change) -> None:
            if change.field.key not in OWNER_KEYS:
                servers.check(change)
            elif not change.value and change.field.key == RESP_OWNER:
                raise FormError.one("value", OWNER_REQUIRED)
            elif change.value and store.find_person(change.value) is None:
                raise FormError.one("value", UNKNOWN_PERSON)

        def hits(f: dict[str, str]) -> list[tuple[int, object]]:
            view = ctx.filtered(f.get("q", "")[:200], f.get("status", ""))
            systems = only_mine(
                with_tenant(view.systems, ctx.repository.tenants(), f.get("tenant", "")),
                mine_ids(ctx, user_id, f.get("mine", "")),
            )
            if band := valid_band(f.get("band", "")):
                systems = in_band(systems, ratings_of(ctx, view), band)
            server_ids.update(servers.server_ids_by_system())
            wanted = {server_ids[s.id] for s in systems if s.id in server_ids}
            records.update(
                (server.id, server) for server in servers.list_servers() if server.id in wanted
            )
            return [(system.id, system) for system in systems]

        def item(change: Change, raw: object) -> Item:
            system = cast(SystemRecord, raw)
            if change.field.key in OWNER_KEYS:
                person, visible, owners = owners_of(change)
                current = owners.get(system.id, Owners(system.id))
                return owner_item(change, system, person, visible, current)
            server = records.get(server_ids.get(system.id, 0))
            if server is None:
                return Item(system.id, system.name, "", NO_RECORD)
            return servers.item(change, server, system.name)

        def write(change: Change, rows: list[Row]) -> None:
            if change.field.key not in OWNER_KEYS:
                servers.write(change, rows, records)
                return
            person, _, _ = owners_of(change)
            uid = person[0] if person else None
            is_owner = change.field.key == RESP_OWNER
            for row in rows:
                current = store.get(row.id)
                try:
                    store.save(
                        row.id,
                        owner_id=uid if is_owner else current.owner_id,
                        deputy_id=current.deputy_id if is_owner else uid,
                        note=current.note,
                        by=username,
                    )
                except ValueError as exc:
                    # In der Vorschau geprüft; hier nur, wenn sich seither etwas geändert hat.
                    logger.warning("Verantwortliche von %s nicht gespeichert: %s", row.name, exc)

        return BulkList(
            "Server / Systeme",
            f"{PREFIX}/bulk",
            f"{PREFIX}/",
            FILTERS,
            fields(servers, choices, store),
            hits,
            item,
            write,
            check,
        )

    @router.post("/bulk", response_class=HTMLResponse)
    async def systems_bulk(request: Request, session: SessionDep) -> Response:
        return await bulkedit.run(
            request,
            session,
            target(session.user.id, session.user.username),
            ctx.render,
            ctx.note,
        )

    return router
