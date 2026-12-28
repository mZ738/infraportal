"""Schwachstellen: Konstanten der Oberfläche."""

from __future__ import annotations

import logging
from pathlib import Path

from ...config import VULNERABILITIES_APP

logger = logging.getLogger("infraportal.vulnerabilities.web")
PREFIX = f"/{VULNERABILITIES_APP}"
_PACKAGE_DIR = Path(__file__).parent.parent
_MAX_BODY_BYTES = 16 * 1024
PAGE_SIZE = 100
ALL = 500_000
"""Obergrenze für Übersicht, Listen und Export: mehr Funde lädt keine Seite auf einmal."""
TAB_MANUAL, TAB_AUTO, TAB_FIXED = "manual", "auto", "fixed"
TABS = {
    TAB_MANUAL: "Manuelle Behebung",
    TAB_AUTO: "Automatische Behebung",
    TAB_FIXED: "Behoben",
}
SEVERITIES = (4, 3, 2, 1)
_FLASH = {
    "run_started": ("success", "Der Abruf läuft im Hintergrund."),
    "run_busy": ("info", "Es läuft schon ein Abruf."),
    "run_off": (
        "error",
        "Der Abruf ist nicht eingerichtet (Verwaltung → Anbindungen, Security Center).",
    ),
}
