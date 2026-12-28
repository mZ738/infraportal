"""Einstellungen der Anwendung „Tickets“ (seit 3.15.0), unter Verwaltung."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from ..env import ConfigError, env_bool, env_int, env_str
from ..integrations.azuredevops.config import MAX_WORK_ITEM_ID, _reference_name

MAX_EPICS = 50
MAX_NAMES = 20
DEFAULT_PARENT_TYPES = ("User Story",)
DEFAULT_POINTS_FIELD = "Microsoft.VSTS.Scheduling.StoryPoints"
DEFAULT_PRIORITY_FIELD = "Microsoft.VSTS.Common.Priority"
DEFAULT_STORY_TASKS = ("Umsetzung", "Test")
MAX_STORY_TASKS = 10
MAX_STORY_TASK_NAME = 60
"""Azure DevOps nimmt Titel bis 255 Zeichen; so bleiben für den Titel der User Story über 190."""
DEFAULT_HIDDEN_STATES = ("Closed", "Removed", "Done", "Geschlossen", "Entfernt", "Erledigt")
"""Annahme: So heißen die Endzustände der mitgelieferten Prozesse (englisch und deutsch)."""


@dataclass(frozen=True)
class TicketAppSettings:
    epics: tuple[int, ...] = ()
    """Nummern der Epics, unter denen Aufgaben entstehen dürfen; leer = nichts wählbar."""
    parent_types: tuple[str, ...] = DEFAULT_PARENT_TYPES
    """Typen, unter denen eine Aufgabe angelegt wird, so wie sie im Projekt heißen."""
    task_type: str = ""
    """Typ der angelegten Aufgabe; leer = der zentrale (``AZDO_WORK_ITEM_TYPE``)."""
    hidden_states: tuple[str, ...] = DEFAULT_HIDDEN_STATES
    """Elemente in diesen Zuständen stehen nicht zur Auswahl."""
    cache_minutes: int = 5
    """So lange gilt die gelesene Hierarchie; „Neu laden“ liest sofort."""
    tenant_required: bool = False
    points_field: str = DEFAULT_POINTS_FIELD
    """Feld der Story Points (Spezialfunktionen, seit 4.2.0)."""
    priority_field: str = DEFAULT_PRIORITY_FIELD
    story_tasks: tuple[str, ...] = DEFAULT_STORY_TASKS
    """Aufgaben, die „Aufgaben zur User Story anlegen“ anlegt, in dieser Reihenfolge."""

    def is_parent(self, work_item_type: str) -> bool:
        return work_item_type.casefold() in {name.casefold() for name in self.parent_types}

    def is_hidden(self, state: str) -> bool:
        return state.casefold() in {name.casefold() for name in self.hidden_states}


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
    return tuple(found) or default


def _story_tasks(raw: str | None) -> tuple[str, ...]:
    """Ein Name je Zeile; leer = die Vorgabe, doppelte zählen einmal (wie jede Liste)."""
    key = "TICKETS_STORY_TASKS"
    found: list[str] = []
    for part in (raw or "").replace("\n", ",").split(","):
        name = " ".join(part.split())
        if name and name.casefold() not in {known.casefold() for known in found}:
            found.append(name)
    if len(found) > MAX_STORY_TASKS:
        raise ConfigError(f"{key}: höchstens {MAX_STORY_TASKS} Aufgaben")
    if any(len(name) > MAX_STORY_TASK_NAME or not name.isprintable() for name in found):
        raise ConfigError(f"{key}: je Name höchstens {MAX_STORY_TASK_NAME} druckbare Zeichen")
    return tuple(found) or DEFAULT_STORY_TASKS


def _epics(raw: str | None) -> tuple[int, ...]:
    found: list[int] = []
    for part in (raw or "").replace("\n", ",").replace(";", ",").split(","):
        text = part.strip().removeprefix("#").strip()
        if not text:
            continue
        if not (text.isascii() and text.isdigit()) or len(text) > 10:
            raise ConfigError("TICKETS_EPICS: nur die Nummern der Epics, eine je Zeile")
        number = int(text)
        if not 1 <= number <= MAX_WORK_ITEM_ID:
            raise ConfigError("TICKETS_EPICS: nur die Nummern der Epics, eine je Zeile")
        if number not in found:
            found.append(number)
    if len(found) > MAX_EPICS:
        raise ConfigError(f"TICKETS_EPICS: höchstens {MAX_EPICS} Epics")
    return tuple(found)


def load_ticket_settings(source: Mapping[str, str]) -> TicketAppSettings:
    env = dict(source)
    task_type = env_str(env, "TICKETS_TASK_TYPE") or ""
    if "/" in task_type or len(task_type) > 128:
        raise ConfigError("TICKETS_TASK_TYPE muss der Name eines Arbeitselementtyps sein")
    return TicketAppSettings(
        epics=_epics(env.get("TICKETS_EPICS")),
        parent_types=_names(
            env.get("TICKETS_PARENT_TYPES"), "TICKETS_PARENT_TYPES", DEFAULT_PARENT_TYPES
        ),
        task_type=task_type,
        hidden_states=_names(
            env.get("TICKETS_HIDDEN_STATES"), "TICKETS_HIDDEN_STATES", DEFAULT_HIDDEN_STATES
        ),
        cache_minutes=env_int(env, "TICKETS_CACHE_MINUTES", 5, 0, 1440),
        tenant_required=env_bool(env, "TICKETS_TENANT_REQUIRED", False),
        points_field=_reference_name(env, "TICKETS_FIELD_POINTS", DEFAULT_POINTS_FIELD),
        priority_field=_reference_name(env, "TICKETS_FIELD_PRIORITY", DEFAULT_PRIORITY_FIELD),
        story_tasks=_story_tasks(env.get("TICKETS_STORY_TASKS")),
    )
