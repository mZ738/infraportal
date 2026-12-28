"""Felder, die Azure DevOps an den Typen eines Imports verlangt (seit 4.4.0).

Dasselbe Feld kann je Typ eine eigene Liste erlaubter Werte haben. Die Vorschau fragt deshalb für
jede Liste einmal und nennt die Typen, für die sie gilt. Das Mandantenfeld steht immer dabei, sonst
nur, was Pflicht ist, keine Vorgabe hat und was das Portal nicht selbst füllt.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, replace

from ..integrations.azuredevops.client import AzureDevOpsError
from ..integrations.azuredevops.config import AzureDevOpsConfig
from .form import FormError
from .tree import TicketClient

TENANT_NAME = "mandant"
MAX_VALUE = 255
Values = dict[str, dict[str, str]]
"""Typ → Referenzname → Wert."""


@dataclass(frozen=True)
class ImportField:
    key: str
    """Name im Formular; ändert sich mit der Liste, damit kein alter Wert in eine neue gerät."""
    name: str
    reference: str
    types: tuple[str, ...]
    allowed: tuple[str, ...]
    required: bool
    preset: str = ""


def _text(value: object) -> str:
    return "" if value is None or isinstance(value, dict | list) else str(value)


def _allowed(item: dict[str, object]) -> tuple[str, ...]:
    values = item.get("allowedValues")
    return tuple(text for v in values if (text := _text(v))) if isinstance(values, list) else ()


def _is_tenant(name: str, reference: str, devops: AzureDevOpsConfig) -> bool:
    if devops.tenant_field:
        return reference.casefold() == devops.tenant_field.casefold()
    return name.casefold() == TENANT_NAME


def match(allowed: tuple[str, ...], value: str) -> str | None:
    """Der Wert in der Schreibweise der Liste; ohne Liste gilt jeder."""
    if not allowed:
        return value
    return next((entry for entry in allowed if entry.casefold() == value.casefold()), None)


def type_details(
    client: TicketClient, project: str, types: list[str]
) -> dict[str, list[dict[str, object]]]:
    """Felder je Typ; gibt es einen Typ im Projekt nicht, nennt die Meldung ihn."""
    found: dict[str, list[dict[str, object]]] = {}
    for kind in types:
        try:
            found[kind] = client.type_fields(project, kind)
        except AzureDevOpsError as exc:
            raise AzureDevOpsError(
                f"Typ „{kind}“ im Projekt {project} nicht lesbar: {exc}"
            ) from None
    return found


# Englische Namen aus den Standardprozessen und ihr Name in einem deutschsprachigen Azure DevOps.
# Nur Vorschläge für die Auswahl; gilt nur, wenn das Projekt den Typ unter diesem Namen hat.
_GERMAN = {
    "task": "Aufgabe",
    "bug": "Fehler",
    "issue": "Problem",
    "test case": "Testfall",
    "impediment": "Hindernis",
}


def unknown_types(types: list[str], available: list[str]) -> list[str]:
    """Typen der Datei, die das Projekt nicht genau so kennt (seit 4.5.0)."""
    known = set(available)
    return [kind for kind in types if kind not in known]


def suggest_type(kind: str, available: list[str], task_type: str) -> str:
    """Vorschlag für einen unbekannten Typ: derselbe Name in anderer Schreibweise, der deutsche
    Name oder für „Task“ der Aufgabentyp der Anbindung; sonst leer."""
    names = {name.casefold(): name for name in available}
    guesses = [kind, _GERMAN.get(kind.casefold(), "")]
    if kind.casefold() == "task":
        guesses.append(task_type)
    return next((names[g.casefold()] for g in guesses if g and g.casefold() in names), "")


def requires(details: dict[str, list[dict[str, object]]], reference: str) -> list[str]:
    """Typen, an denen das Feld Pflicht ist und keine Vorgabe hat."""
    return [
        kind
        for kind, items in details.items()
        if any(
            _text(item.get("referenceName")).casefold() == reference.casefold()
            and item.get("alwaysRequired") is True
            and not _text(item.get("defaultValue"))
            for item in items
        )
    ]


def wanted(
    details: dict[str, list[dict[str, object]]],
    devops: AzureDevOpsConfig,
    parent: dict[str, object],
) -> list[ImportField]:
    """Was die Vorschau abfragt. Vorbelegt ist der feste Wert der Anbindung, sonst der Wert des
    Elements, unter dem alles entsteht, soweit die Liste des Typs ihn kennt."""
    fixed = {name.casefold() for name, _ in devops.fixed_fields}
    own = {devops.description_field.casefold(), devops.due_date_field.casefold()}
    above = {name.casefold(): _text(value) for name, value in parent.items()}
    found: dict[str, ImportField] = {}
    for kind, items in details.items():
        for item in items:
            reference = _text(item.get("referenceName"))
            name = _text(item.get("name")) or reference
            folded = reference.casefold()
            # Titel, Bereich, Status und die übrigen Systemfelder setzt das Portal oder der Server.
            if not reference or folded.startswith("system.") or folded in fixed | own:
                continue
            tenant = _is_tenant(name, reference, devops)
            required = item.get("alwaysRequired") is True
            default = _text(item.get("defaultValue"))
            if not tenant and (not required or default):
                continue
            allowed = _allowed(item)
            source = "\x1f".join((folded, *allowed))
            key = "field-" + hashlib.sha256(source.encode()).hexdigest()[:12]
            known = found.get(key)
            if known is not None:
                found[key] = replace(
                    known,
                    types=(*known.types, kind),
                    required=known.required or (required and not default),
                )
                continue
            preset = above.get(folded, "")
            if tenant and devops.tenant_field and devops.tenant:
                preset = devops.tenant
            found[key] = ImportField(
                key=key,
                name=name,
                reference=reference,
                types=(kind,),
                allowed=allowed,
                required=required and not default,
                preset=(match(allowed, preset) or "") if preset else "",
            )
    return sorted(found.values(), key=lambda entry: (not entry.required, entry.name.casefold()))


def chosen(
    fields: list[ImportField], entered: dict[str, str], tags: list[str], devops: AzureDevOpsConfig
) -> Values:
    """Prüft die Eingabe. Ein leeres Mandantenfeld nimmt den gewählten Mandanten, wenn es genau
    einer ist und die Liste des Typs ihn so kennt."""
    result: Values = {}
    for entry in fields:
        label = f"{entry.name} ({', '.join(entry.types)})"
        value = " ".join(entered.get(entry.key, "").split())
        if not value and len(tags) == 1 and _is_tenant(entry.name, entry.reference, devops):
            value = match(entry.allowed, tags[0]) or ""
        if not value:
            if entry.required:
                raise FormError(f"Bitte „{label}“ angeben; Azure DevOps verlangt es.", entry.key)
            continue
        if len(value) > MAX_VALUE:
            raise FormError(f"„{label}“ hat höchstens {MAX_VALUE} Zeichen.", entry.key)
        exact = match(entry.allowed, value)
        if exact is None:
            raise FormError(f"„{label}“: bitte einen Wert aus der Liste wählen.", entry.key)
        for kind in entry.types:
            result.setdefault(kind, {})[entry.reference] = exact
    return result
