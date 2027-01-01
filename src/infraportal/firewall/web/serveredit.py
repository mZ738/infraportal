"""Serverformular vor gleichzeitigem Bearbeiten schützen (``infraportal.edits``).

Verglichen werden die Felder des Servers, die des Systems und die Verantwortlichen zusammen: Sie
stehen in einem Formular. Die weiteren Adressen sind darin ein Feld.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace

from ...edits import SEEN, EditConflictError, Field
from ...systems.models import INVENTORY_TITLES
from ...team_term import TERM
from ..validation import AddressInput, ServerInput
from .serverowners import OWNER_FORM_FIELDS, OwnerFields, OwnerRaw

TEXT_FIELDS = (
    "name",
    "ip_address",
    "network",
    "vlan",
    "team",
    "environment",
    "applications",
    "products",
    "description",
    "tenants",
)
MORE = "addresses"
SystemRaw = tuple[str, str]
"""Inventarisierung und „Extern erreichbar“, wie abgeschickt; leer, wo das Formular sie nicht
zeigt."""


@dataclass(frozen=True)
class SystemFields:
    """Was das Formular vom System zeigt: Inventarisierung und „Extern erreichbar“."""

    inventory: str
    external: bool


def _line(row: AddressInput) -> str:
    network, vlan = row.network.strip(), row.vlan.strip()
    parts = [row.ip_address.strip(), f"Netz {network}" if network else ""]
    return ", ".join(part for part in (*parts, f"VLAN {vlan}" if vlan else "") if part)


def _server_values(values: ServerInput) -> dict[str, str]:
    more = "\n".join(_line(row) for row in values.more if not row.is_blank)
    return {**{name: getattr(values, name) for name in TEXT_FIELDS}, MORE: more}


def stored_values(
    values: ServerInput, system: SystemFields | None, owners: OwnerFields | None
) -> dict[str, str]:
    """Der gespeicherte Stand, wie das Formular ihn zeigt."""
    found = _server_values(values)
    if system is not None:
        found |= {"inventory": system.inventory, "external": "1" if system.external else "0"}
    if owners is not None:
        people = ("" if uid is None else str(uid) for uid in (owners.owner_id, owners.deputy_id))
        found |= dict(zip(OWNER_FORM_FIELDS, (*people, owners.note), strict=True))
    return found


def sent_values(
    values: ServerInput, system: SystemRaw, owners: OwnerRaw, seen: str
) -> dict[str, str]:
    """Das abgeschickte Formular; Felder, die es nicht trug, fehlen."""
    shown = zip(("inventory", "external"), system, strict=True)
    people = zip(OWNER_FORM_FIELDS, owners, strict=True) if owners is not None else ()
    return {
        **_server_values(values),
        **{name: value for name, value in shown if value},
        **dict(people),
        SEEN: seen,
    }


def titles(people: Mapping[str, str]) -> dict[str, Field | str]:
    """Die Felder in der Meldung; ``people``: Nummer → Name für Person und Vertretung."""
    return {
        "name": "Server / System",
        "ip_address": "IP-Adresse",
        "network": "Netz",
        "vlan": "VLAN",
        "team": TERM.one,
        "resp_owner": Field("Verantwortlich", people),
        "environment": "Umgebung",
        "applications": "Anwendung",
        "products": "Produkte",
        "inventory": Field("Inventarisierung", INVENTORY_TITLES),
        "external": Field("Extern erreichbar", {"0": "nein", "1": "ja"}),
        "description": "Notizen",
        "resp_deputy": Field("Vertretung", people),
        "resp_note": "Weitere Verantwortliche (Text)",
        MORE: "Weitere Adressen",
        "tenants": "Mandanten",
    }


def after_conflict(
    conflict: EditConflictError, values: ServerInput, stored: ServerInput, owners: OwnerRaw
) -> tuple[ServerInput, SystemRaw, OwnerRaw]:
    """Was das Formular nach einem Konflikt zeigt: eigene Eingaben und übernommene Werte."""
    found = conflict.values
    merged = replace(
        values, **{name: found[name] for name in TEXT_FIELDS}, address_id=stored.address_id
    )
    if any(item.name == MORE for item in conflict.taken):
        # Samt Kennungen, an denen die Regeln der Adressen hängen.
        merged = replace(merged, more=stored.more)
    if owners is not None:
        owner, deputy, note = (found[name] for name in OWNER_FORM_FIELDS)
        owners = (owner, deputy, note)
    return merged, (found.get("inventory", ""), found.get("external", "")), owners
