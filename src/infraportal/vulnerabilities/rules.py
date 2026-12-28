"""Regeln der Anwendung „Schwachstellen“: automatisch oder manuell behoben, Frist je Fund."""

from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import datetime, timedelta
from fnmatch import fnmatchcase

from .config import SEVERITY_LOW, VulnerabilitySettings

PREFIX_FAMILY = "family:"
PREFIX_NAME = "name:"


def is_automatic(patterns: Sequence[str], name: str, family: str) -> bool:
    """Passt ein Muster auf Familie oder Name des Plugins?

    Ein Muster beginnt mit ``family:`` oder ``name:``; ohne Vorsatz gilt es für beide. ``*`` und
    ``?`` wie in Dateinamen, Groß- und Kleinschreibung zählt nicht.
    """
    low_name, low_family = name.casefold(), family.casefold()
    for raw in patterns:
        pattern = raw.strip()
        lowered = pattern.casefold()
        if lowered.startswith(PREFIX_FAMILY):
            if fnmatchcase(low_family, lowered[len(PREFIX_FAMILY) :].strip()):
                return True
        elif lowered.startswith(PREFIX_NAME):
            if fnmatchcase(low_name, lowered[len(PREFIX_NAME) :].strip()):
                return True
        elif lowered and (fnmatchcase(low_name, lowered) or fnmatchcase(low_family, lowered)):
            return True
    return False


def due_days(
    settings: VulnerabilitySettings, severity: int, *, exploit: bool, external: bool
) -> int:
    """Tage ab der ersten Sichtung, bis ein Fund behoben sein soll.

    Je Schweregrad eine Zahl; ein verfügbarer Exploit und ein extern erreichbarer Server
    verkürzen sie je um ihren Anteil (Vorgabe je die Hälfte). Aufgerundet, mindestens ein Tag.
    """
    index = min(max(severity, SEVERITY_LOW), len(settings.due_days)) - 1
    days = float(settings.due_days[index])
    if exploit:
        days *= settings.due_exploit_percent / 100
    if external:
        days *= settings.due_external_percent / 100
    return max(1, math.ceil(days))


def due_at(
    settings: VulnerabilitySettings,
    first_seen: datetime | None,
    severity: int,
    *,
    exploit: bool,
    external: bool,
) -> datetime | None:
    if first_seen is None:
        return None
    return first_seen + timedelta(
        days=due_days(settings, severity, exploit=exploit, external=external)
    )
