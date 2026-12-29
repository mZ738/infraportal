"""Berichte: Konstanten der Oberfläche."""

from __future__ import annotations

from pathlib import Path

from ...config import REPORTS_APP

PREFIX = f"/{REPORTS_APP}"
_PACKAGE_DIR = Path(__file__).parent.parent
_MAX_BODY_BYTES = 32 * 1024
OVERVIEW, VULN, TICKETS = "", "/schwachstellen", "/tickets"
SUMMARY = "/zusammenfassung"
FLASH = {
    "note_saved": ("ok", "Anmerkung gespeichert."),
    "note_deleted": ("ok", "Anmerkung gelöscht."),
    "note_confirm": ("error", "Bitte das Löschen der Anmerkung bestätigen."),
    "note_changed": (
        "error",
        "Die Anmerkung wurde inzwischen geändert oder gelöscht, es wurde nichts gelöscht.",
    ),
}
