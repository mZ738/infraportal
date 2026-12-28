"""Berichte: Konstanten der Oberfläche."""

from __future__ import annotations

from pathlib import Path

from ...config import REPORTS_APP

PREFIX = f"/{REPORTS_APP}"
_PACKAGE_DIR = Path(__file__).parent.parent
_MAX_BODY_BYTES = 16 * 1024
OVERVIEW, VULN, TICKETS = "", "/schwachstellen", "/tickets"
SUMMARY = "/zusammenfassung"
