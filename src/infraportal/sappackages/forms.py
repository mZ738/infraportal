"""Formular eines Punkts: Werte für die Anzeige und Prüfung der Eingaben."""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from datetime import date

from ..dates import field_day, format_day, parse_day
from ..fielderrors import Collector
from ..integrations.azuredevops.config import MAX_WORK_ITEM_ID
from .models import (
    MAX_DESCRIPTION,
    MAX_TENANTS,
    MAX_TITLE,
    NO_SYSTEM,
    STATUS_OPEN,
    STATUS_TITLES,
    Item,
    ItemData,
    split_tenants,
)

MAX_TASK_ID = 999_999_999
MAX_SYSTEM = 100
FIELDS = (
    "checklist",
    "system",
    "title",
    "description",
    "tenants",
    "assignee",
    "due_on",
    "status",
    "ticket",
    "task",
)


def values_of(item: Item | None, checklist: str, system: str = "") -> dict[str, str]:
    if item is None:
        return {
            **dict.fromkeys(FIELDS, ""),
            "checklist": checklist,
            "system": "" if system == NO_SYSTEM else system,
            "status": STATUS_OPEN,
        }
    return {
        "checklist": item.checklist,
        "system": item.system,
        "title": item.title,
        "description": item.description,
        "tenants": item.tenants,
        "assignee": str(item.assignee_id or ""),
        "due_on": format_day(item.due_on),
        "status": item.status,
        "ticket": str(item.ticket_id or ""),
        "task": str(item.task_id or ""),
    }


def shown(values: dict[str, str]) -> dict[str, str]:
    """Die Eingaben für die Wiederanzeige nach einem Fehler."""
    return {**values, "due_on": field_day(values["due_on"])}


def _number(raw: str, limit: int, prefix: str = "") -> int | None:
    """„12“ oder „#12“, bei einer Aufgabe auch ihr Verweis „#tasks/12“; leer ist None."""
    text = raw.strip().removeprefix("#").removeprefix(prefix)
    if not text:
        return None
    if not (text.isascii() and text.isdigit() and len(text) <= 10 and 0 < int(text) <= limit):
        raise ValueError("Nur die Nummer eingeben, z. B. 12345")
    return int(text)


def parse(
    values: dict[str, str],
    item: Item | None,
    people: Collection[int],
    task_known: Callable[[int], bool],
    lists: Mapping[str, str],
    systems: Sequence[str] = (),
    assigned: Mapping[str, str] | None = None,
) -> ItemData:
    """Prüft das Formular. Eine gesperrte Person und eine Aufgabe, die der Benutzer nicht sehen
    darf, bleiben an einem Punkt stehen, solange er sie nicht ändert.

    ``assigned``: Checkliste je System (seit 4.5.0). Ein System, das einer anderen Checkliste
    gehört, ist nur erlaubt, wenn der Punkt schon so dort steht."""
    collector = Collector()
    title = " ".join(values["title"].split())
    system = " ".join(values["system"].split())
    # Bekannte Systeme in der Schreibweise der Liste: „p01“ und „P01“ sind dasselbe.
    system = next((name for name in systems if name.casefold() == system.casefold()), system)
    description = values["description"].replace("\r\n", "\n").strip()
    tenants = ", ".join(split_tenants(values["tenants"]))
    assignee: int | None = None
    due_on: date | None = None
    ticket: int | None = None
    task: int | None = None
    with collector.field("checklist"):
        if values["checklist"] not in lists:
            raise ValueError("Bitte eine Checkliste wählen")
    with collector.field("system"):
        if not system or system == NO_SYSTEM:
            raise ValueError("Bitte das System angeben")
        if len(system) > MAX_SYSTEM:
            raise ValueError(f"Höchstens {MAX_SYSTEM} Zeichen")
        owner = (assigned or {}).get(system.casefold(), values["checklist"])
        unchanged = (
            item is not None
            and item.system.casefold() == system.casefold()
            and item.checklist == values["checklist"]
        )
        if owner != values["checklist"] and owner in lists and not unchanged:
            raise ValueError(f"„{system}“ gehört zur Checkliste {lists[owner]}")
    with collector.field("title"):
        if not title:
            raise ValueError("Bitte den Punkt benennen")
        if len(title) > MAX_TITLE:
            raise ValueError(f"Höchstens {MAX_TITLE} Zeichen")
    with collector.field("description"):
        if len(description) > MAX_DESCRIPTION:
            raise ValueError(f"Höchstens {MAX_DESCRIPTION} Zeichen")
    with collector.field("tenants"):
        if len(tenants) > MAX_TENANTS:
            raise ValueError(f"Höchstens {MAX_TENANTS} Zeichen")
    with collector.field("assignee"):
        raw = values["assignee"].strip()
        if raw:
            keep = item is not None and raw == str(item.assignee_id or "")
            if not keep and raw not in {str(number) for number in people}:
                raise ValueError("Diese Person ist nicht wählbar")
            assignee = int(raw)
    with collector.field("due_on"):
        due_on = parse_day(values["due_on"]) if values["due_on"].strip() else None
    with collector.field("status"):
        if values["status"] not in STATUS_TITLES:
            raise ValueError("Bitte einen Status wählen")
    with collector.field("ticket"):
        ticket = _number(values["ticket"], MAX_WORK_ITEM_ID)
    with collector.field("task"):
        task = _number(values["task"], MAX_TASK_ID, "tasks/")
        keep = item is not None and task == item.task_id
        if task is not None and not keep and not task_known(task):
            raise ValueError(f"Aufgabe {task} gibt es nicht oder du darfst sie nicht sehen")
    collector.raise_if_any()
    return ItemData(
        checklist=values["checklist"],
        title=title,
        description=description,
        tenants=tenants,
        assignee_id=assignee,
        due_on=due_on,
        status=values["status"],
        ticket_id=ticket,
        task_id=task,
        system=system,
    )
