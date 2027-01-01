"""Verwaltung: was ein abgeschicktes Formular der Einstellungen ändert."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping

from ..env import ConfigError
from ..runtime_settings import (
    DEFINITIONS,
    SECRET_TARGETS,
    SETTING_TITLES,
    SettingDefinition,
    check_secret,
    normalize_value,
    page_title,
    tab_of,
)
from ..secretstore import SecretBox


class SettingError(ConfigError):
    """Ein Wert ist ungültig; ``setting`` nennt das Feld."""

    def __init__(self, setting: str, message: str) -> None:
        super().__init__(message)
        self.setting = setting


def _elsewhere(key: str, tab: str) -> str:
    """Wo ein Secret steht, wenn nicht auf dieser Seite (das Konto der
    Dokumentation steht unter „Anbindungen“, ihre Ordner im Reiter der Anwendung)."""
    definition = next((d for d in DEFINITIONS if d.key == key), None)
    if definition is None or tab_of(definition) == tab:
        return ""
    page = page_title(tab_of(definition)) or tab_of(definition)
    return f" (Seite „{page}“, Abschnitt „{definition.group}“)"


def collect(
    definitions: Iterable[SettingDefinition],
    values: Mapping[str, str],
    mine: Collection[str],
    raw_stored: Mapping[str, str],
    stored: Mapping[str, str],
    box: SecretBox,
) -> tuple[dict[str, str], dict[str, str]]:
    """Die geänderten Einstellungen einer Seite: im Klartext (nur für die Prüfung) und so, wie
    sie gespeichert werden (Secrets verschlüsselt). ``mine``: in diesem Formular geändert."""
    changes: dict[str, str] = {}
    to_store: dict[str, str] = {}
    tab = ""
    for definition in definitions:
        key = definition.key
        tab = tab_of(definition)
        if definition.generated:
            continue
        try:
            if definition.kind == "secret":
                # Leeres Feld: unverändert. Häkchen: entfernen. Sonst neu setzen.
                if values.get(f"clear__{key}") == "1" and key in raw_stored:
                    changes[key] = to_store[key] = ""
                elif values.get(key, "").strip():
                    secret = check_secret(values[key])
                    changes[key] = secret
                    to_store[key] = box.encrypt(secret)
                continue
            if key not in values or key not in mine:
                continue
            value = normalize_value(values[key], definition.kind)
        except ConfigError as exc:
            raise SettingError(key, str(exc)) from exc
        if value != stored.get(key, ""):
            changes[key] = to_store[key] = value
    for secret_key, targets in SECRET_TARGETS.items():
        # Neue Adresse, Port oder Verschlüsselung: Das gespeicherte Secret geht nicht mit, es
        # wird neu eingegeben oder entfernt.
        moved = [t for t in targets if changes.get(t) and changes[t] != stored.get(t, "")]
        if moved and raw_stored.get(secret_key) and secret_key not in changes:
            raise SettingError(
                secret_key,
                f"{SETTING_TITLES[moved[0]]} ändert sich: Bitte "
                f"„{SETTING_TITLES[secret_key]}“{_elsewhere(secret_key, tab)} neu "
                "eingeben oder entfernen. Ein gespeichertes Passwort oder Token "
                "geht nicht an ein neues Ziel.",
            )
    return changes, to_store
