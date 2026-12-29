"""Einstellungen der Anwendung „AD-Gruppen-Wächter“ (seit 3.25.0), unter Verwaltung."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass

from ..env import ConfigError, env_bool, env_int

MAX_GROUPS = 200
_DOMAIN = re.compile(r"[a-z0-9-]+(\.[a-z0-9-]+)+")


@dataclass(frozen=True)
class WatchSettings:
    groups: tuple[tuple[str, str], ...] = ()
    """Beobachtete Gruppen als (Domäne, Name); leer = nichts wird gelesen oder gespeichert."""
    interval_minutes: int = 1440
    """Abstand der Prüfung; 0 = nur von Hand."""
    nested: bool = True
    """Auch Mitglieder zählen, die über verschachtelte Gruppen dazugehören."""
    alert: bool = True
    """Eine Änderung meldet das Monitoring als Warnung, ohne Namen."""
    alert_hours: int = 24
    """So lange nach einer Änderung bleibt die Warnung stehen."""
    keep_days: int = 400
    """So lange bleiben die festgehaltenen Änderungen."""
    idle_days: int = 90
    """Ab so vielen Tagen ohne Anmeldung heißt ein Konto „lange nicht angemeldet“ (nur Anzeige)."""


def parse_groups(raw: str | None) -> tuple[tuple[str, str], ...]:
    """``firma.example\\Gruppe`` je Zeile (auch mit Komma getrennt, so speichert das Portal)."""
    message = (
        "ADWATCH_GROUPS: je Zeile Domäne und Gruppe mit Rückstrich, "
        "z. B. firma.example\\Gruppe-Admins"
    )
    found: list[tuple[str, str]] = []
    for part in (raw or "").replace("\n", ",").split(","):
        text = part.strip()
        if not text:
            continue
        domain, separator, name = text.partition("\\")
        domain, name = domain.strip().lower().rstrip("."), " ".join(name.split())
        if not separator or not name or len(name) > 256 or not _DOMAIN.fullmatch(domain):
            raise ConfigError(message)
        if (domain, name.casefold()) not in {(d, n.casefold()) for d, n in found}:
            found.append((domain, name))
    if len(found) > MAX_GROUPS:
        raise ConfigError(f"ADWATCH_GROUPS: höchstens {MAX_GROUPS} Gruppen")
    return tuple(found)


def load_watch_settings(source: Mapping[str, str]) -> WatchSettings:
    env = dict(source)
    return WatchSettings(
        groups=parse_groups(env.get("ADWATCH_GROUPS")),
        interval_minutes=env_int(env, "ADWATCH_INTERVAL_MINUTES", 1440, 0, 10080),
        nested=env_bool(env, "ADWATCH_NESTED", True),
        alert=env_bool(env, "ADWATCH_ALERT", True),
        alert_hours=env_int(env, "ADWATCH_ALERT_HOURS", 24, 1, 720),
        keep_days=env_int(env, "ADWATCH_KEEP_DAYS", 400, 7, 3650),
        idle_days=env_int(env, "ADWATCH_IDLE_DAYS", 90, 1, 3650),
    )
