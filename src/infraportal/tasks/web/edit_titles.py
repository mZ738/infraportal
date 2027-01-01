"""Aufgaben: Namen der Felder in der Meldung zu gleichzeitigem Bearbeiten (``edits.guard``)."""

from __future__ import annotations

from collections.abc import Iterable

from ...edits import Field
from ...monthrules import NTH, WEEKDAYS
from ..models import PRIORITY_TITLES, STATUS_TITLES
from ..presets import ChecklistPreset
from ..recurrence import RECURRENCE_TITLES
from .common import FIELD_TITLES, PRESET_TITLES


class PeopleField(Field):
    """Mehrere Personen in einem Feld: aus „3 7“ werden ihre Namen."""

    def show(self, value: str) -> str:
        labels = self.choices or {}
        return ", ".join(sorted(filter(None, map(labels.get, value.split())), key=str.casefold))


def people_value(ids: Iterable[int]) -> str:
    return " ".join(str(uid) for uid in sorted(ids))


def _recurrence_titles() -> dict[str, Field | str]:
    return {
        "recurrence": Field("Wiederholung", RECURRENCE_TITLES),
        "recurrence_nth": Field(
            "Wiederholung, Woche im Monat", {str(n): f"am {title}" for n, title in NTH.items()}
        ),
        "recurrence_weekday": Field(
            "Wiederholung, Wochentag", {str(n): name for n, name in enumerate(WEEKDAYS)}
        ),
        "recurrence_offset": "Wiederholung, Tage nach dem Patchday",
    }


def task_titles(labels: dict[int, str]) -> dict[str, Field | str]:
    """``labels``: Anzeigename je Benutzer."""
    people = {str(uid): label for uid, label in labels.items()}
    return {
        **FIELD_TITLES,
        "start_on": "Beginn",
        "assignee": Field(FIELD_TITLES["assignee"], people),
        "contributors": PeopleField(FIELD_TITLES["contributors"], people),
        "status": Field(FIELD_TITLES["status"], STATUS_TITLES),
        "priority": Field(FIELD_TITLES["priority"], PRIORITY_TITLES),
        **_recurrence_titles(),
    }


def task_preset_titles(checklists: Iterable[ChecklistPreset]) -> dict[str, Field | str]:
    names = {str(item.id): item.name for item in checklists}
    return {
        **{name: title for name, title in PRESET_TITLES.items() if name != "items"},
        "priority": Field("Priorität", PRIORITY_TITLES),
        "checklist": Field(PRESET_TITLES["checklist"], names),
        **_recurrence_titles(),
    }


def checklist_preset_titles() -> dict[str, str]:
    return {name: PRESET_TITLES[name] for name in ("name", "team", "items")}
