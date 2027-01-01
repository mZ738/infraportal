"""Formular „Server anlegen/bearbeiten“ (seit 2.5.0 in Server / Systeme).

Verwaltet werden Server in Server / Systeme. Das Firewall-Management hängt denselben Router
ein, damit fehlende Stammdaten beim Anlegen von Regeln gleich dort ergänzt werden; es braucht dafür
das Schreibrecht in Server / Systeme und schreibt denselben Datensatz.

Die Daten bleiben dieselben: ein Server des Firewall-Managements (Name, IP-Adresse, Netz,
VLAN, weitere Adressen, Anwendungen, Sachgebiet, Produkte, Notizen) und das gleichnamige
System, das ``create_server`` anlegt oder findet.

Bis 3.70.x lag das Modul im Kern (``infraportal/serverform.py``). Seit 3.71.0
gehört es dem Firewall-Management, dessen Tabelle ``servers`` es schreibt. Server / Systeme
bekommt den Router über ``web/server_bridge.py`` (Protokoll ``ServerForm``).
"""

from __future__ import annotations

import ipaddress
import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import FormData
from starlette.exceptions import HTTPException as StarletteHTTPException

from ... import dnslookup, edits, hostnames
from ...config import FIREWALL_APP, Settings
from ...fielderrors import Collector, FormError
from ...repository import Session
from ...suggestions import SuggestionStore
from ...systems.models import INVENTORY_TITLES, SystemConflictError
from ...systems.repositories import SystemRepository
from ...systems.web.server_form_return import BACK_TARGETS
from ...ui.kit import Note, ReadForm, Render, current_session, require_write
from ..models import DuplicateServerError, IpVersionConflictError, ServerRecord
from ..repository import Repository as FirewallRepository
from ..validation import AddressInput, ServerInput
from . import serveredit
from .serveredit import SystemFields
from .serverowners import OwnerForm, OwnerRaw, owner_raw

logger = logging.getLogger(__name__)

# Weitere Adressen eines Servers (seit 1.27.0): addr-<n>-id|ip_address|network|vlan.
_ADDRESS_FIELD = re.compile(r"^addr-(\d{1,2})-(id|ip_address|network|vlan)$")
MAX_SERVER_ADDRESSES = 16
MAX_SERVER_FIELDS = len(ServerInput.FIELDS) + 4 * MAX_SERVER_ADDRESSES + 12
# Rücksprungziele und DNS-Hinweise: systems/web/server_form_return.py (seit 3.71.0).


def addresses_from_form(form: FormData) -> tuple[AddressInput, ...]:
    """Weitere Adressen in Formularreihenfolge (Lücken in der Nummerierung schaden nicht)."""
    fields: dict[int, dict[str, str]] = {}
    for key, value in form.items():
        match = _ADDRESS_FIELD.match(key)
        if match and isinstance(value, str):
            fields.setdefault(int(match.group(1)), {})[match.group(2)] = value
    rows = [AddressInput(**fields[index]) for index in sorted(fields)]
    return tuple(rows[: MAX_SERVER_ADDRESSES - 1])


def _field(form: FormData, name: str) -> str:
    value = form.get(name)
    return value if isinstance(value, str) else ""


def values_from_form(form: FormData) -> ServerInput:
    return ServerInput.from_form(
        {name: _field(form, name) for name in ServerInput.FIELDS}, addresses_from_form(form)
    )


@dataclass(frozen=True)
class AddressLookup:
    """Ergebnis von „Adresse nachschlagen“ für die Anzeige im Formular."""

    queried: str
    result: dnslookup.Lookup
    filled: bool = False
    """Die erste Adresse wurde ins leere Feld IP-Adresse eingetragen."""
    network_from: str = ""
    """Name des Servers, von dem Netz und VLAN übernommen wurden."""
    source: str = "dns"
    """dns oder system: Die Adressen stammen aus der Meldung des Systems (seit 1.31.0)."""
    added: int = 0
    """So viele Adressen kamen mit „Alle Adressen übernehmen“ als weitere Adressen dazu."""
    missing: tuple[str, ...] = ()
    """Gefundene Adressen, die noch nicht im Formular stehen."""


def dns_hint(name: str, ip_addresses: tuple[str, ...], suffixes: tuple[str, ...]) -> str:
    """Leer (passt), mismatch (Name zeigt woandershin) oder unknown (nicht auflösbar)."""
    result = dnslookup.lookup(name, suffixes)
    if not result.found:
        return "unknown"
    known = {str(ipaddress.ip_address(ip)) for ip in ip_addresses}
    return "" if known & set(result.addresses) else "mismatch"


def _with_fqdn(values: ServerInput, suffixes: tuple[str, ...], stored: str = "") -> ServerInput:
    """Der Name als FQDN (seit 1.33.0): Ein Kurzname wird über das DNS ergänzt.

    Ein unveränderter älterer Name (``stored``) bleibt, wie er ist: Sonst ließe sich ein Server
    mit Kurznamen nicht mehr bearbeiten, solange das DNS ihn nicht kennt.
    """
    if stored and values.name.strip().casefold() == stored.casefold():
        return replace(values, name=stored)
    return replace(values, name=hostnames.complete(values.name, suffixes))


def validated_with_fqdn(
    values: ServerInput, suffixes: tuple[str, ...], stored: str = ""
) -> ServerInput:
    """Prüft das Formular samt FQDN-Regel und nennt alle Fehler auf einmal.

    Scheitert der Name, laufen die übrigen Felder trotzdem durch die Prüfung, damit die
    Fehlerübersicht jeden Fehler nennt; die Meldung zum Namen steht vorn.
    """
    errors = Collector()
    candidate = values
    with errors.field("name"):
        candidate = _with_fqdn(values, suffixes, stored)
    try:
        valid = candidate.validated(require_team=True)
    except FormError as exc:
        for key, message in exc.errors.items():
            errors.errors.setdefault(key, message)
        errors.raise_if_any()
        raise
    errors.raise_if_any()
    return valid


def server_field_error(exc: ValueError) -> ValueError:
    """Fehler aus der Datenbank dem Feld zuordnen (Name doppelt, IP-Version passt nicht)."""
    if isinstance(exc, DuplicateServerError | hostnames.HostnameError | SystemConflictError):
        return FormError.one("name", str(exc))
    if isinstance(exc, IpVersionConflictError):
        return FormError.one(exc.field, str(exc))
    return exc


def _back(value: str) -> str:
    return value if value in BACK_TARGETS else ""


@dataclass(frozen=True)
class FormPlace:
    """Wo das Formular eingehängt ist und wohin es nach dem Speichern führt."""

    prefix: str
    """Pfad der Anwendung, in der der Router hängt (/systems oder /firewall)."""
    saved_url: Callable[[int, int | None, str, str, str], str]
    """(Server, System, back, Meldung, DNS-Hinweis) → Ziel nach dem Speichern."""
    cancel_url: Callable[[ServerRecord | None, int | None, str], str]
    """(Server, System, back) → Ziel von „Abbrechen“ und dem Link oben."""
    system_fields: bool = False
    """Zeigt Inventarisierung und „Extern erreichbar“ des Systems mit im Formular (seit
    3.51.0, nur in Server / Systeme). Bis dahin standen beide als eigene kleine Formulare
    auf der Seite des Servers."""
    hints: Mapping[str, str] = field(default_factory=dict)
    """Satz über dem Formular je ``back``, etwa wie es nach dem Speichern weitergeht."""


def create_router(
    *,
    settings: Settings,
    database_repository: FirewallRepository,
    systems: SystemRepository,
    suggestion_store: SuggestionStore,
    render: Render,
    read_form: ReadForm,
    note: Note,
    place: FormPlace,
) -> APIRouter:
    """Router mit /servers/new und /servers/{server_id}/edit unter ``place.prefix``."""
    router = APIRouter()
    repository = database_repository
    suffixes = settings.dns_search_suffixes

    def system_addresses(name: str) -> list[tuple[str, str]]:
        """(IP-Adresse, Netz) aus der letzten Meldung des Systems mit diesem Namen."""
        found = systems.find_by_name(name)
        return [(a.ip, a.network) for a in found.addresses] if found else []

    def free_server_names(lists: dict[str, list[str]]) -> list[str]:
        """Einträge der Liste Server / System, zu denen es noch keinen Server gibt."""
        taken = {server.name.casefold() for server in repository.list_servers()}
        return [name for name in lists["system"] if name.casefold() not in taken]

    def load_server(server_id: int) -> ServerRecord:
        server = repository.get_server(server_id)
        # Seit 3.37.0: Ein Client-Netz bearbeitet nur das Firewall-Management.
        if server is None or server.is_client_net:
            raise StarletteHTTPException(status_code=404)
        return server

    def system_fields(system_id: int | None) -> SystemFields | None:
        """Stand am System; None, wo das Formular die beiden Felder nicht zeigt."""
        if not place.system_fields or system_id is None:
            return None
        record = systems.get_system(system_id)
        return SystemFields(record.inventory, record.external) if record else None

    def chosen_system_fields(system_id: int | None, raw: tuple[str, str]) -> SystemFields | None:
        """Der Stand am System, überlagert von dem, was im Formular gewählt wurde."""
        current = system_fields(system_id)
        if current is None:
            return None
        inventory, external = raw
        return SystemFields(
            inventory if inventory in INVENTORY_TITLES else current.inventory,
            external == "1" if external in ("0", "1") else current.external,
        )

    def apply_system_fields(
        request: Request, session: Session, system_id: int | None, raw: tuple[str, str]
    ) -> None:
        """Speichert, was sich an Inventarisierung und „Extern erreichbar“ geändert hat."""
        current = system_fields(system_id)
        wanted = chosen_system_fields(system_id, raw)
        if system_id is None or current is None or wanted is None:
            return
        record = systems.get_system(system_id)
        name = record.name if record else ""
        if wanted.inventory != current.inventory:
            systems.set_inventory(system_id, wanted.inventory)
            note(request, session, "Inventarisierung ändern", f"{name}: {wanted.inventory}")
        if wanted.external != current.external:
            systems.set_external(system_id, wanted.external)
            text = "ja" if wanted.external else "nein"
            note(request, session, "Extern erreichbar ändern", f"{name}: {text}")

    owners = OwnerForm(systems, note, shown=place.system_fields)
    owner_fields, checked_owners, apply_owners = owners.fields, owners.checked, owners.apply

    def stored_values(server_id: int) -> dict[str, str]:
        """Der gespeicherte Stand aller Felder des Formulars, frisch gelesen."""
        system_id = systems.server_system_id(server_id)
        return serveredit.stored_values(
            load_server(server_id).as_input(),
            system_fields(system_id),
            owner_fields(system_id, None),
        )

    def existing(name: str) -> tuple[str, str] | None:
        """(Name, Adresse) des Eintrags, den es mit diesem Namen schon gibt (seit 3.70.0);
        auch ein Server, den die Übersicht des Firewall-Managements gerade ausblendet."""
        server_id = repository.find_server_id_by_name(name)
        server = repository.get_server(server_id) if server_id is not None else None
        if server is None:
            return None
        if server.is_client_net:
            return server.name, f"/{FIREWALL_APP}/servers/{server.id}"
        return server.name, place.cancel_url(server, systems.server_system_id(server.id), "")

    def duplicate_of(exc: ValueError) -> tuple[str, str] | None:
        return existing(exc.name) if isinstance(exc, DuplicateServerError) else None

    def form_page(
        request: Request,
        session: Session,
        *,
        server: ServerRecord | None,
        system_id: int | None,
        back: str,
        values: ServerInput,
        system_raw: tuple[str, str] = ("", ""),
        owners_raw: OwnerRaw = None,
        error: ValueError | None = None,
        status_code: int = 200,
        lookup: AddressLookup | None = None,
        duplicate: tuple[str, str] | None = None,
        seen: str = "",
    ) -> Response:
        # Weitere Adressen (seit 1.27.0). Seit 1.28.0 ist nur eine leere Zeile sichtbar; die
        # übrigen sind ausgeblendet, und address-rows.js zeigt die nächste, sobald die letzte
        # ausgefüllt ist. Ohne JavaScript kommt die nächste leere Zeile nach dem Speichern.
        free = max(0, MAX_SERVER_ADDRESSES - 1 - len(values.more))
        # Einmal je Seite: Die Übersicht der Listen zählt die Verwendung in allen Anwendungen.
        lists = suggestion_store.for_forms()
        action = (
            f"{place.prefix}/servers/{server.id}/edit" if server else f"{place.prefix}/servers/new"
        )
        return render(
            request,
            "server_form.html",
            session,
            server=server,
            system_id=system_id,
            back=back,
            hint=place.hints.get(back, ""),
            form_action=action,
            cancel_url=place.cancel_url(server, system_id, back),
            values=values,
            address_rows=[*values.more, *(AddressInput() for _ in range(free))],
            visible_address_rows=len(values.more) + 1,
            name_options=free_server_names(lists),
            lists=lists,
            error=error,
            lookup=lookup,
            system_fields=chosen_system_fields(system_id, system_raw),
            owner_fields=owner_fields(system_id, owners_raw),
            inventory_titles=INVENTORY_TITLES,
            duplicate=duplicate,
            form_seen=seen,
            name_check_url=None if server else f"{place.prefix}/servers/new/name-check",
            status_code=status_code,
        )

    def network_of(address: str) -> tuple[str, str, str]:
        """Netz, VLAN und Name eines erfassten Servers, dessen Netz die Adresse enthält."""
        ip = ipaddress.ip_address(address)
        for other in repository.list_servers():
            for known in other.addresses:
                if known.network and ip in ipaddress.ip_network(known.network, strict=False):
                    return known.network, "" if known.vlan is None else str(known.vlan), other.name
        return "", "", ""

    def address_lookup(values: ServerInput, *, take_all: bool) -> tuple[ServerInput, AddressLookup]:
        """„Adresse nachschlagen“ (seit 1.28.0): speichert nichts, füllt nur das Formular.

        Eine schon eingetragene Adresse bleibt stehen. Netz und VLAN kommen von einem
        bestehenden Server, dessen Netz die gefundene Adresse enthält. ``take_all`` trägt
        zusätzlich jede weitere gefundene Adresse als weitere Adresse ein.
        """
        # Seit 1.31.0 zuerst die Meldung des Systems, sonst das DNS.
        reported = system_addresses(values.name)
        source = "system" if reported else "dns"
        if reported:
            result = dnslookup.Lookup(values.name.strip(), tuple(ip for ip, _ in reported))
        else:
            result = dnslookup.lookup(values.name, suffixes)
        reported_networks = dict(reported)

        def network_for(address: str) -> tuple[str, str, str]:
            network, vlan, origin = network_of(address)
            return reported_networks.get(address) or network, vlan, origin

        filled = False
        network_from = ""
        added = 0
        if result.found and not values.ip_address.strip():
            address = result.addresses[0]
            values = replace(values, ip_address=address)
            filled = True
            if not values.network.strip() and not values.vlan.strip():
                network, vlan, network_from = network_for(address)
                values = replace(values, network=network, vlan=vlan)

        def present() -> set[str]:
            entered = [values.ip_address, *(row.ip_address for row in values.more)]
            return {value.strip() for value in entered if value.strip()}

        if result.found and take_all:
            more = [row for row in values.more if not row.is_blank]
            for address in result.addresses:
                if address in present() or len(more) >= MAX_SERVER_ADDRESSES - 1:
                    continue
                network, vlan, origin = network_for(address)
                more.append(AddressInput(ip_address=address, network=network, vlan=vlan))
                values = replace(values, more=tuple(more))
                network_from = network_from or origin
                added += 1
        missing = tuple(a for a in result.addresses if a not in present())
        return values, AddressLookup(
            values.name.strip(), result, filled, network_from, source, added, missing
        )

    def saved(server_id: int, back: str, message: str, values: ServerInput) -> Response:
        hint = dns_hint(values.name, tuple(a.ip_address for a in values.addresses), suffixes)
        system_id = systems.server_system_id(server_id)
        return RedirectResponse(
            place.saved_url(server_id, system_id, back, message, hint), status_code=303
        )

    def system_of(raw: str) -> int | None:
        """Nummer eines Systems ohne Server, das mit diesem Formular einen bekommt."""
        if not raw.isascii() or not raw.isdigit():
            return None
        system = systems.get_system(int(raw))
        return system.id if system is not None else None

    @router.get("/servers/new", response_class=HTMLResponse)
    def server_new_form(
        request: Request, back: str = "", system: str = "", name: str = ""
    ) -> Response:
        require_write(request)
        session = current_session(request)
        system_id = system_of(system)
        values = ServerInput(name=" ".join(name.split())[:253])
        found: AddressLookup | None = None
        if system_id is not None:
            record = systems.get_system(system_id)
            values = ServerInput(name=record.name if record else "")
            # Seit 2.6.0: Hat der Server schon Adressen gemeldet, stehen sie gleich im Formular
            # (wie „Adresse nachschlagen“, nur aus der Meldung, ohne DNS).
            if record is not None and record.addresses:
                values, found = address_lookup(values, take_all=True)
        return form_page(
            request,
            session,
            server=None,
            system_id=system_id,
            back=_back(back),
            values=values,
            lookup=found,
        )

    @router.get("/servers/new/name-check")
    def name_check(request: Request, name: str = "") -> Response:
        """Seit 3.70.0: Gibt es den Namen schon? Für den Hinweis beim Tippen (name-check.js).
        Ein Kurzname wird wie beim Speichern mit den DNS-Suchsuffixen ergänzt; gefragt wird
        nur die Datenbank, nicht das DNS."""
        require_write(request)
        name = " ".join(name.split())[:253]
        candidates = [name] if "." in name else [name, *(f"{name}.{s}" for s in suffixes)]
        found = next((hit for c in candidates if name and (hit := existing(c))), None)
        name_found, url = found or ("", "")
        return JSONResponse({"name": name_found, "url": url})

    @router.post("/servers/new", response_class=HTMLResponse)
    async def server_create(request: Request) -> Response:
        session = current_session(request)
        async with read_form(request, session.csrf_token, max_fields=MAX_SERVER_FIELDS) as form:
            values = values_from_form(form)
            back = _back(_field(form, "back") or request.query_params.get("back", ""))
            system_id = system_of(_field(form, "system"))
            system_raw = (_field(form, "inventory"), _field(form, "external"))
            owners_raw = owner_raw(form)
            wants_lookup = "lookup" in form or "lookup_all" in form
            take_all = "lookup_all" in form

        def handle() -> Response:
            common = {
                "server": None,
                "system_id": system_id,
                "back": back,
                "system_raw": system_raw,
                "owners_raw": owners_raw,
            }
            if wants_lookup:
                filled, found = address_lookup(values, take_all=take_all)
                return form_page(request, session, values=filled, lookup=found, **common)
            try:
                valid = validated_with_fqdn(values, suffixes)
                owners_wanted = checked_owners(owners_raw, valid.team)
                if system_id is not None:
                    # Ein System ohne Server bekommt seinen Server; ein geänderter Name benennt
                    # das System um, statt ein zweites anzulegen.
                    record = systems.get_system(system_id)
                    if record is not None and record.name.casefold() != valid.name.casefold():
                        # Gibt es den Server schon, scheitert das Anlegen. Dann darf vorher
                        # nichts umbenannt werden: Das Umbenennen auf einen vorhandenen Namen
                        # führt beide Systeme zusammen und war bis 2.6.3 schon gespeichert,
                        # wenn das Formular den Fehler meldete.
                        if repository.find_server_id_by_name(valid.name) is not None:
                            raise DuplicateServerError(valid.name)
                        systems.rename_system(system_id, valid.name)
                server_id = repository.create_server(valid, session.user)
            except ValueError as exc:
                return form_page(
                    request,
                    session,
                    values=values,
                    error=server_field_error(exc),
                    status_code=400,
                    duplicate=duplicate_of(exc),
                    **common,
                )
            logger.info("Server %s von %s angelegt", server_id, session.user.username)
            note(request, session, "Server anlegen", valid.name)
            if system_id is not None:
                # Das System kann beim Anlegen umbenannt worden sein; es gilt das des Servers.
                apply_system_fields(
                    request, session, systems.server_system_id(server_id), system_raw
                )
            # Auch für einen ganz neuen Server: Sein System entsteht mit dem Anlegen.
            apply_owners(request, session, systems.server_system_id(server_id), owners_wanted)
            return saved(server_id, back, "server_added", valid)

        return await run_in_threadpool(handle)

    @router.get("/servers/{server_id}/edit", response_class=HTMLResponse)
    def server_edit_form(request: Request, server_id: int, back: str = "") -> Response:
        require_write(request)
        session = current_session(request)
        # Vor den gezeigten Werten gelesen: Eine Änderung dazwischen fällt beim Speichern auf.
        seen = edits.mark(stored_values(server_id))
        server = load_server(server_id)
        return form_page(
            request,
            session,
            server=server,
            system_id=systems.server_system_id(server.id),
            back=_back(back),
            values=server.as_input(),
            seen=seen,
        )

    @router.post("/servers/{server_id}/edit", response_class=HTMLResponse)
    async def server_edit(request: Request, server_id: int) -> Response:
        session = current_session(request)
        async with read_form(request, session.csrf_token, max_fields=MAX_SERVER_FIELDS) as form:
            values = values_from_form(form)
            back = _back(_field(form, "back") or request.query_params.get("back", ""))
            system_raw = (_field(form, "inventory"), _field(form, "external"))
            owners_raw = owner_raw(form)
            wants_lookup = "lookup" in form or "lookup_all" in form
            take_all = "lookup_all" in form
            seen = _field(form, edits.SEEN)

        def handle() -> Response:
            server = load_server(server_id)
            system_id = systems.server_system_id(server.id)
            common = {
                "server": server,
                "system_id": system_id,
                "back": back,
                "system_raw": system_raw,
                "owners_raw": owners_raw,
                "seen": seen,
            }
            if wants_lookup:
                filled, found = address_lookup(values, take_all=take_all)
                return form_page(request, session, values=filled, lookup=found, **common)
            try:
                valid = validated_with_fqdn(values, suffixes, stored=server.name)
                owners_wanted = checked_owners(owners_raw, valid.team)
                with edits.guard(
                    systems.database,
                    f"servers/{server.id}",
                    lambda: stored_values(server.id),
                    serveredit.sent_values(values, system_raw, owners_raw, seen),
                    serveredit.titles(owners.people(system_id)),
                    session,
                ):
                    if not repository.update_server(server.id, valid):
                        raise StarletteHTTPException(status_code=404)
                    note(request, session, "Server ändern", valid.name)
                    # Umbenennen kann zwei Systeme zusammenführen; es gilt das des Servers.
                    system_id = systems.server_system_id(server.id)
                    apply_system_fields(request, session, system_id, system_raw)
                    apply_owners(request, session, system_id, owners_wanted)
            except edits.EditConflictError as exc:
                current = load_server(server_id)
                shown, system_shown, owners_shown = serveredit.after_conflict(
                    exc, values, current.as_input(), owners_raw
                )
                return form_page(
                    request,
                    session,
                    server=current,
                    system_id=systems.server_system_id(server_id),
                    back=back,
                    values=shown,
                    system_raw=system_shown,
                    owners_raw=owners_shown,
                    seen=exc.values[edits.SEEN],
                    error=exc,
                    status_code=exc.status_code,
                )
            except ValueError as exc:  # inkl. DuplicateServerError, IpVersionConflictError
                return form_page(
                    request,
                    session,
                    values=values,
                    error=server_field_error(exc),
                    status_code=400,
                    duplicate=duplicate_of(exc),
                    **common,
                )
            logger.info("Server %s von %s geändert", server.id, session.user.username)
            return saved(server.id, back, "server_saved", valid)

        return await run_in_threadpool(handle)

    return router
