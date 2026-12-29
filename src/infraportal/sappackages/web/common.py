"""Konstanten und kleine Helfer der Oberfläche."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from pathlib import Path
from urllib.parse import urlencode

from ...config import SAPPACKAGES_APP
from ..models import NO_SYSTEM

PREFIX = f"/{SAPPACKAGES_APP}"
_PACKAGE_DIR = Path(__file__).parent.parent
_MAX_BODY_BYTES = 64 * 1024
_FLASH = {
    "saved": ("success", "Gespeichert."),
    "deleted": ("success", "Gelöscht."),
    "reset": ("success", "Alle Punkte der Liste für dieses System stehen auf Offen."),
    "copied": (
        "success",
        "Kopiert. Punkte, die das Zielsystem schon hatte, blieben dort, wie sie sind.",
    ),
    "copied_none": ("info", "Nichts kopiert: Das Zielsystem hat alle gewählten Punkte schon."),
    "in_use": ("error", "Eine Checkliste mit Punkten lässt sich nicht löschen."),
}
MAX_TENANT_CHOICES = 500
"""So viele Mandanten bietet „Alle auf Offen setzen“ höchstens an."""


def known_list(raw: str, lists: Mapping[str, str]) -> str:
    """Die gewählte Liste, sonst die erste; leer, wenn es keine gibt (seit 4.6.0 möglich)."""
    return raw if raw in lists else next(iter(lists), "")


def known_system(raw: str, choices: Iterable[str]) -> str:
    """Das gewählte System in der Schreibweise der Liste; leer, wenn es dort nicht steht."""
    wanted = " ".join(raw.split()).casefold()
    if wanted == NO_SYSTEM:
        return NO_SYSTEM
    return next((name for name in choices if name.casefold() == wanted), "")


def systems_for(
    checklist: str,
    choices: Iterable[str],
    assigned: Mapping[str, str],
    counts: Mapping[str, Mapping[str, int]],
) -> list[str]:
    """Die Systeme, die in dieser Checkliste zur Wahl stehen (seit 4.5.0): ohne Zuweisung,
    dieser zugewiesen oder mit Punkten in ihr (die sollen nicht unerreichbar werden)."""
    return [
        name
        for name in choices
        if assigned.get(name.casefold(), checklist) == checklist
        or counts.get(name.casefold(), {}).get(checklist)
    ]


def system_title(system: str) -> str:
    return "ohne System" if system == NO_SYSTEM else system


def list_url(checklist: str, system: str = "", *, descending: bool = False, msg: str = "") -> str:
    query = {"list": checklist}
    if system:
        query["system"] = system
    if descending:
        query["dir"] = "desc"
    if msg:
        query["msg"] = msg
    return f"{PREFIX}/?{urlencode(query)}"
