"""„Als geklärt markiert“: gemeinsame Form für Befunde aus einem Ereignis (seit 3.63.0).

Ein fehlgeschlagener Automic-Lauf oder eine Änderung an einer AD-Gruppe lässt sich nicht
beheben, nur klären. Die Anwendungen merken sich dafür, **bis zu welchem Zeitpunkt** geklärt
ist. Alles bis dahin meldet sich nicht mehr, ein späteres Ereignis wieder. Für Server steht
dasselbe in ``systems/cleared.py``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

MAX_REASON = 300


@dataclass(frozen=True)
class ClearMark:
    until: datetime
    """Ereignisse bis zu diesem Zeitpunkt gelten als geklärt."""
    by: str
    at: datetime
    reason: str = ""


def clean_reason(text: str) -> str:
    return " ".join(text.split())[:MAX_REASON]
