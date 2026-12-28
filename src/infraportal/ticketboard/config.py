"""Einstellungen der Anwendung „Ticket-Übersicht“ (seit 3.23.0), unter Verwaltung."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from ..env import ConfigError, env_int, env_str
from ..integrations.azuredevops.config import _reference_name

MAX_NAMES = 30
MAX_DAYS = 3650
DEFAULT_EXCLUDED_STATES = ("Closed", "Removed", "Done", "Geschlossen", "Entfernt", "Erledigt")
"""Annahme: So heißen die Endzustände der mitgelieferten Prozesse (englisch und deutsch)."""
DEFAULT_EXCLUDED_TYPES = ("User Story", "Epic", "Feature")
DEFAULT_PRIORITY_FIELD = "Microsoft.VSTS.Common.Priority"
DEFAULT_DAYS_BY_PRIORITY = (("1", 3), ("2", 7), ("3", 14), ("4", 30))
"""Vorgabe für das mitgelieferte Feld „Priority“ (1 = höchste). Ein eigener Prozess mit Werten
wie „Kritisch“ oder „Hoch“ trägt seine Stufen in der Verwaltung ein."""


@dataclass(frozen=True)
class BoardSettings:
    projects: tuple[str, ...] = ()
    """Namensteile der Projekte; leer = alle, die das Zugriffstoken sieht."""
    excluded_states: tuple[str, ...] = DEFAULT_EXCLUDED_STATES
    excluded_types: tuple[str, ...] = DEFAULT_EXCLUDED_TYPES
    excluded_tag: str = ""
    """Tickets mit einem Tag, das diesen Text enthält, fehlen; leer = keine Ausnahme."""
    priority_field: str = DEFAULT_PRIORITY_FIELD
    days_by_priority: tuple[tuple[str, int], ...] = DEFAULT_DAYS_BY_PRIORITY
    default_days: int = 30
    """Frist für Tickets ohne Priorität oder mit einer, die nicht aufgeführt ist."""
    interval_minutes: int = 360
    """Abstand des Abrufs im Hintergrund; 0 = nur von Hand."""

    def threshold(self, priority: str) -> int:
        """Tage ohne Änderung, ab denen ein Ticket dieser Priorität als liegengeblieben gilt."""
        wanted = priority.strip().casefold()
        for name, days in self.days_by_priority:
            if name.casefold() == wanted:
                return days
        return self.default_days

    @property
    def min_days(self) -> int:
        """Kürzeste Frist: Ab diesem Alter liefert die Abfrage Tickets; genau prüft das Portal."""
        return min([self.default_days, *(days for _, days in self.days_by_priority)])

    def wants_project(self, name: str) -> bool:
        lowered = name.casefold()
        return not self.projects or any(part.casefold() in lowered for part in self.projects)


def _names(raw: str | None, key: str, default: tuple[str, ...]) -> tuple[str, ...]:
    if raw is None or not raw.strip():
        return default
    found: list[str] = []
    for part in raw.replace("\n", ",").split(","):
        name = " ".join(part.split())
        if name and name.casefold() not in {known.casefold() for known in found}:
            found.append(name)
    if len(found) > MAX_NAMES or any(len(name) > 128 or "/" in name for name in found):
        raise ConfigError(f"{key}: höchstens {MAX_NAMES} Namen, je höchstens 128 Zeichen, ohne /")
    return tuple(found)


def _days_by_priority(raw: str | None) -> tuple[tuple[str, int], ...]:
    """``Kritisch=3`` je Zeile; leer = die Vorgabe."""
    if raw is None or not raw.strip():
        return DEFAULT_DAYS_BY_PRIORITY
    message = (
        "TICKETBOARD_DAYS_BY_PRIORITY: je Zeile „Priorität=Tage“, z. B. Hoch=7 "
        f"(Tage 0 bis {MAX_DAYS})"
    )
    found: list[tuple[str, int]] = []
    for part in raw.replace("\n", ",").split(","):
        if not part.strip():
            continue
        name, separator, days = part.rpartition("=")
        name, days = " ".join(name.split()), days.strip()
        if not separator or not name or len(name) > 64:
            raise ConfigError(message)
        if not (days.isascii() and days.isdigit()) or int(days) > MAX_DAYS:
            raise ConfigError(message)
        if name.casefold() in {known.casefold() for known, _ in found}:
            raise ConfigError(f"TICKETBOARD_DAYS_BY_PRIORITY: „{name}“ steht mehrfach da")
        found.append((name, int(days)))
    if len(found) > MAX_NAMES:
        raise ConfigError(f"TICKETBOARD_DAYS_BY_PRIORITY: höchstens {MAX_NAMES} Prioritäten")
    return tuple(found)


def load_board_settings(source: Mapping[str, str]) -> BoardSettings:
    env = dict(source)
    tag = " ".join((env_str(env, "TICKETBOARD_EXCLUDED_TAG") or "").split())
    if len(tag) > 100:
        raise ConfigError("TICKETBOARD_EXCLUDED_TAG: höchstens 100 Zeichen")
    return BoardSettings(
        projects=_names(env.get("TICKETBOARD_PROJECTS"), "TICKETBOARD_PROJECTS", ()),
        excluded_states=_names(
            env.get("TICKETBOARD_EXCLUDED_STATES"),
            "TICKETBOARD_EXCLUDED_STATES",
            DEFAULT_EXCLUDED_STATES,
        ),
        excluded_types=_names(
            env.get("TICKETBOARD_EXCLUDED_TYPES"),
            "TICKETBOARD_EXCLUDED_TYPES",
            DEFAULT_EXCLUDED_TYPES,
        ),
        excluded_tag=tag,
        priority_field=_reference_name(env, "TICKETBOARD_FIELD_PRIORITY", DEFAULT_PRIORITY_FIELD),
        days_by_priority=_days_by_priority(env.get("TICKETBOARD_DAYS_BY_PRIORITY")),
        default_days=env_int(env, "TICKETBOARD_DAYS_DEFAULT", 30, 0, MAX_DAYS),
        interval_minutes=env_int(env, "TICKETBOARD_INTERVAL_MINUTES", 360, 0, 10080),
    )
