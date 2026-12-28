"""Zu einer User Story die eingestellten Aufgaben anlegen (seit 4.2.0).

Welche das sind, sagt ``TICKETS_STORY_TASKS`` (seit 5.0.0; bis dahin fest im Programm).
Aus der Story kommen Beschreibung, Fälligkeit, „Zugewiesen an“, Mandanten, Story Points und
Priorität; vor dem Titel steht der Name der Aufgabe. Kennt der Typ der Aufgabe ein Feld nicht
(Story Points gibt es dort im mitgelieferten Prozess nicht), bleibt es weg, und die Seite sagt es.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..integrations.azuredevops.client import MAX_TITLE_LENGTH, WorkItemDraft
from ..integrations.azuredevops.config import AzureDevOpsConfig
from .config import TicketAppSettings
from .form import FormError
from .tree import Node, parse_item


@dataclass(frozen=True)
class StoryPlan:
    story: Node
    drafts: tuple[WorkItemDraft, ...]
    skipped: tuple[str, ...]
    """Gefüllte Angaben der Story, die der Typ der Aufgabe nicht kennt."""


def story_title(item: dict[str, object]) -> str:
    fields = item.get("fields")
    title = fields.get("System.Title") if isinstance(fields, dict) else None
    return " ".join(title.split()) if isinstance(title, str) else ""


def _account(value: object) -> str:
    """Konto aus „Zugewiesen an“: Zum Schreiben taugt der eindeutige Name, nicht die Anzeige."""
    if isinstance(value, dict):
        name = value.get("uniqueName") or value.get("displayName")
        return name if isinstance(name, str) else ""
    return value if isinstance(value, str) else ""


def read_story(
    found: list[dict[str, object]], number: int, config: TicketAppSettings
) -> tuple[dict[str, object], Node]:
    """Die Story aus der Antwort: mit allen Feldern und als Element der Hierarchie."""
    item = found[0] if found else {}
    node = parse_item(item)
    if node is None:
        raise FormError(f"#{number} gibt es nicht, oder dein Zugang sieht es nicht.", "story")
    if not config.is_parent(node.type):
        raise FormError(
            f"#{number} ist vom Typ {node.type or 'unbekannt'}, erwartet ist"
            f" {' oder '.join(config.parent_types)}.",
            "story",
        )
    return item, node


def plan(
    item: dict[str, object],
    story: Node,
    config: TicketAppSettings,
    devops: AzureDevOpsConfig,
    known: frozenset[str],
    tenants: list[str],
) -> StoryPlan:
    raw = item.get("fields")
    fields: dict[str, object] = raw if isinstance(raw, dict) else {}
    copied = (
        ("Fälligkeit", devops.due_date_field),
        ("Mandant", devops.tenant_field),
        ("Story Points", config.points_field),
        ("Priorität", config.priority_field),
    )
    extra: list[tuple[str, object]] = []
    skipped: list[str] = []
    for label, name in copied:
        value = fields.get(name) if name else None
        if value in (None, ""):
            continue
        if name.casefold() in known:
            extra.append((name, value))
        else:
            skipped.append(label)
    offered = {name.casefold() for name in tenants}
    description = fields.get(devops.description_field) or fields.get("System.Description")
    title = story_title(item)
    raw_tags = fields.get("System.Tags")
    parts = raw_tags.split(";") if isinstance(raw_tags, str) else []
    tags = tuple(tag.strip() for tag in parts if tag.strip().casefold() in offered)
    drafts = tuple(
        WorkItemDraft(
            project=story.project,
            title=f"{name}: {title}"[:MAX_TITLE_LENGTH],
            # Unverändert das HTML der Story; Azure DevOps bereinigt es wie dort.
            description_html=description if isinstance(description, str) else "",
            assigned_to=_account(fields.get("System.AssignedTo")) or None,
            parent_id=story.id,
            tags=tags,
            area_path=story.area or None,
            iteration_path=story.iteration or None,
            work_item_type=config.task_type or None,
            extra_fields=tuple(extra),
        )
        for name in config.story_tasks
    )
    return StoryPlan(story, drafts, tuple(skipped))
