"""AD-Gruppen-Wächter: Konstanten der Oberfläche."""

from __future__ import annotations

import logging
from pathlib import Path

from ...config import ADWATCH_APP

logger = logging.getLogger("infraportal.adwatch")
PREFIX = f"/{ADWATCH_APP}"
_PACKAGE_DIR = Path(__file__).parent.parent
_MAX_BODY_BYTES = 16 * 1024
DAYS = (7, 30, 90, 365)
DEFAULT_DAYS = 30
MAX_SHOWN = 500
_FLASH = {
    # „Jetzt prüfen“ läuft im Hintergrund.
    "started": (
        "success",
        "Die Prüfung läuft im Hintergrund. Das Ergebnis steht nach dem Neuladen der Seite unter"
        " „Letzte Prüfung“.",
    ),
    "busy": ("info", "Eine Prüfung läuft bereits."),
    "team_saved": ("success", "Das {TERM.one} ist gespeichert."),
    "cleared": (
        "success",
        "Als geklärt markiert. Die Warnung endet mit der nächsten Auswertung; die nächste"
        " Änderung an der Gruppe meldet sich wieder.",
    ),
    "reopened": ("success", "Wieder geöffnet. Die Änderungen melden sich wieder."),
    "nothing": ("info", "Für diese Gruppe gibt es gerade keine Änderung zu klären."),
}


def _days(raw: str | None) -> int:
    return (
        int(raw) if raw and raw.isascii() and raw.isdigit() and int(raw) in DAYS else DEFAULT_DAYS
    )
