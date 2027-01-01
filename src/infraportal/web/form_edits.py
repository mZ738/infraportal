"""Verwaltung: Werte und Titel für den Schutz vor gleichzeitigem Bearbeiten (``edits.py``)."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping

from .. import edits
from ..repository import APP_ROLE_TITLES
from ..runtime_settings import SettingDefinition, SettingsStore, list_lines

STALE_TEMPLATE = (
    "Die Vorlage wurde inzwischen geändert. Hier steht deine Fassung, darunter die gespeicherte."
    " „Vorlage speichern“ ersetzt sie."
)


def setting_values(
    store: SettingsStore, definitions: Iterable[SettingDefinition]
) -> dict[str, str]:
    """Die Einstellungen, wie ihre Felder sie zeigen; Secrets fehlen."""
    stored = store.values()
    return {
        d.key: list_lines(stored.get(d.key, "")) if d.kind == "list" else stored.get(d.key, "")
        for d in definitions
        if d.kind != "secret" and not d.generated
    }


def setting_titles(definitions: Iterable[SettingDefinition]) -> dict[str, edits.Field]:
    def choices(definition: SettingDefinition) -> dict[str, str]:
        if definition.kind == "bool":
            return {"": "Standard", "true": "an", "false": "aus"}
        return {"": "Standard", **dict(definition.choices or ())}

    return {d.key: edits.Field(d.title, choices(d)) for d in definitions}


def cell(index: int, app: str) -> str:
    """Name eines Auswahlfelds der Rollentabellen: Zeile und Anwendung."""
    return f"role:{index}:{app}"


def role_cells(
    rows: Mapping[int, str], apps: Iterable[str], role_of: Callable[[str, str], str]
) -> dict[str, str]:
    """Alle Felder einer Rollentabelle; ``rows`` nennt je Zeile den Benutzer oder das Team."""
    ids = list(apps)
    return {cell(index, app): role_of(name, app) for index, name in rows.items() for app in ids}


def role_titles(rows: Mapping[int, str], apps: Mapping[str, str]) -> dict[str, edits.Field]:
    """``apps``: Kennung und Titel der Anwendungen."""
    return {
        cell(index, app): edits.Field(f"{name}, {title}", APP_ROLE_TITLES)
        for index, name in rows.items()
        for app, title in apps.items()
    }


def team_values(teams: Iterable[str], leads: Iterable[str]) -> dict[str, str]:
    """Die Ankreuzlisten eines Benutzers als Text, unabhängig von der Reihenfolge."""

    def text(names: Iterable[str]) -> str:
        return "\n".join(sorted(names, key=str.casefold))

    return {"teams": text(teams), "leads": text(leads)}
