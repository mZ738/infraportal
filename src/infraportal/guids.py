"""GUIDs von Windows-Installern in einer Schreibweise (seit 3.71.0 ein eigenes Blatt).

Software vergleicht damit ProductCode und UpgradeCode, die Serverliste den UpgradeCode aus dem
Bericht eines Agenten. Bis 3.70.x holte ``systems`` die Funktion aus ``software.installer``; das
war der einzige Import in dieser Richtung und hielt den Zyklus software ↔ systems.
"""

from __future__ import annotations

import re

_GUID = re.compile(
    r"^\{?([0-9A-Fa-f]{8})-?([0-9A-Fa-f]{4})-?([0-9A-Fa-f]{4})-?([0-9A-Fa-f]{4})-?([0-9A-Fa-f]{12})\}?$"
)


def normalize_guid(value: str) -> str:
    """``{abcdef00-…}`` oder ohne Klammern → ``{ABCDEF00-…-000000000001}``, sonst ""."""
    match = _GUID.match((value or "").strip())
    if match is None:
        return ""
    return "{" + "-".join(match.groups()).upper() + "}"
