"""Konstanten der Oberfläche von Lizenzen und Zugänge."""

from __future__ import annotations

from pathlib import Path

from ...config import LICENSES_APP
from ..evaluate import LEVEL_CRITICAL, LEVEL_OK, LEVEL_WARNING
from ..models import SOURCE_AZDO

PREFIX = f"/{LICENSES_APP}"
_PACKAGE_DIR = Path(__file__).parent.parent
_MAX_BODY_BYTES = 64 * 1024
_FLASH = {
    "saved": ("success", "Gespeichert."),
    "deleted": ("success", "Gelöscht."),
    "fetch_started": ("success", "Der Abruf läuft im Hintergrund."),
    "fetch_busy": ("info", "Es läuft schon ein Abruf."),
    "off": ("error", "Keine automatische Quelle eingerichtet."),
    "bulk_saved": ("success", "Sammeländerung gespeichert."),
}
# Ablauf von Hand: Einstellung und Feld in LicenseSettings (seit 3.41.1 auch im Eintrag).
_EXPIRY_SETTINGS = {
    SOURCE_AZDO: ("LICENSES_AZDO_PAT_EXPIRES", "azdo_pat_expires"),
}
LEVEL_FILTERS = {
    "": "alle",
    LEVEL_CRITICAL: "kritisch",
    LEVEL_WARNING: "Warnung",
    LEVEL_OK: "in Ordnung",
}
