"""Hilfen zum Lesen der Konfiguration aus Umgebungsvariablen und KEY=WERT-Dateien."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping, MutableMapping
from pathlib import Path
from urllib.parse import urlsplit


class ConfigError(ValueError):
    """Ungültige oder unvollständige Konfiguration."""


def env_str(env: Mapping[str, str], key: str, default: str | None = None) -> str | None:
    value = env.get(key)
    if value is None:
        return default
    value = value.strip()
    return value if value else default


def env_int(env: Mapping[str, str], key: str, default: int, minimum: int, maximum: int) -> int:
    raw = env_str(env, key)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigError(f"{key} muss eine ganze Zahl sein") from exc
    if not minimum <= value <= maximum:
        raise ConfigError(f"{key} muss zwischen {minimum} und {maximum} liegen")
    return value


def env_bool(env: Mapping[str, str], key: str, default: bool) -> bool:
    raw = env_str(env, key)
    if raw is None:
        return default
    lowered = raw.lower()
    if lowered in {"1", "true", "yes", "on"}:
        return True
    if lowered in {"0", "false", "no", "off"}:
        return False
    raise ConfigError(f"{key} muss true oder false sein")


def parse_base_url(raw: str | None, key: str = "BASE_URL") -> str | None:
    if raw is None:
        return None
    parts = urlsplit(raw)
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        raise ConfigError(f"{key} muss eine absolute http(s)-URL sein")
    if parts.path not in {"", "/"}:
        raise ConfigError(f"{key} darf keinen Pfad enthalten (die Apps liegen unter festen Pfaden)")
    return raw.rstrip("/")


_CLOCK = re.compile(r"([01][0-9]|2[0-3]):[0-5][0-9]")


def parse_clock(raw: str | None, key: str, default: str = "07:00") -> str:
    """Uhrzeit als HH:MM (eine Stelle bei der Stunde erlaubt); leer = ``default``."""
    value = (raw or "").strip() or default
    if len(value) == 4 and value[1] == ":":
        value = "0" + value
    if not _CLOCK.fullmatch(value):
        raise ConfigError(f"{key}: Uhrzeit als HH:MM, z. B. 07:00")
    return value


_ENV_KEY = re.compile(r"^[A-Z][A-Z0-9_]*$")


def read_env_file(path: Path) -> dict[str, str]:
    """Liest eine KEY=VALUE-Datei (wie Docker env_file). Keine Variablen-Ersetzung.

    Fehlermeldungen nennen nur die Zeilennummer, nie den Inhalt, da Werte Geheimnisse sein können.
    """
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise ConfigError(f"Konfigurationsdatei nicht lesbar: {path}") from exc
    values: dict[str, str] = {}
    for number, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        key, separator, value = stripped.partition("=")
        key = key.strip()
        if not separator or not _ENV_KEY.match(key):
            raise ConfigError(f"{path}: Zeile {number} ist kein gültiger Eintrag (KEY=WERT)")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        values[key] = value
    return values


def apply_env_file(path: Path, environ: MutableMapping[str, str] | None = None) -> None:
    """Übernimmt Werte aus der Datei; bereits gesetzte Umgebungsvariablen haben Vorrang."""
    target = os.environ if environ is None else environ
    for key, value in read_env_file(path).items():
        target.setdefault(key, value)
