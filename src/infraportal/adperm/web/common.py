"""AD-Berechtigungen: Konstanten der Oberfläche."""

from __future__ import annotations

import logging
from pathlib import Path

from ...config import AD_APP

logger = logging.getLogger("infraportal.adperm.web")

AD_UNAVAILABLE = "Das AD hat nicht geantwortet. Bitte später erneut versuchen."
"""Antwort an den Browser statt des Ausnahmetexts; der steht im Log."""
PREFIX = f"/{AD_APP}"
_PACKAGE_DIR = Path(__file__).parent.parent
_MAX_BODY_BYTES = 1024 * 1024 + 64 * 1024


_FLASH = {
    "saved": ("success", "Gespeichert."),
    "deleted": ("success", "Gelöscht."),
}
