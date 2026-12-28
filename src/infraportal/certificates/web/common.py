"""Gemeinsame Hilfen der Web-Oberfläche: Sitzungen, Middleware, Formulare."""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlencode

from starlette.datastructures import FormData

from ...ui.kit import SessionDep
from ...ui.kit import form_str as _form_str
from ..repository import (
    METADATA_COLUMNS,
)

logger = logging.getLogger(__name__)

_PACKAGE_DIR = Path(__file__).parent.parent
_FORM_OVERHEAD_BYTES = 64 * 1024
_SAFE_FILENAME = re.compile(r"[^A-Za-z0-9._-]+")
_PENDING_UPLOAD_TTL = timedelta(minutes=30)
# Alle Metadatenfelder plus CSRF-Token und etwas Reserve für Browser-Zusätze.
_METADATA_FORM_FIELDS = len(METADATA_COLUMNS) + 4

_FLASH_MESSAGES: dict[str, tuple[str, str]] = {
    "added": ("success", "Zertifikat wurde hinzugefügt."),
    "import_saved": ("success", "Zertifikat wurde übernommen. Weiter mit dem nächsten."),
    "import_skipped": ("info", "Zertifikat übersprungen. Weiter mit dem nächsten."),
    "replaced": (
        "success",
        "Zertifikat wurde ersetzt. Das bisherige ist archiviert und unten verlinkt.",
    ),
    "duplicate": ("info", "Dieses Zertifikat ist bereits vorhanden."),
    "saved": ("success", "Änderungen wurden gespeichert."),
    "bulk_saved": ("success", "Sammeländerung gespeichert."),
    "already_replaced": ("info", "Dieses Zertifikat wurde bereits ersetzt."),
    "upload_expired": ("info", "Der Upload ist abgelaufen. Bitte die Datei erneut hochladen."),
    "archived": ("success", "Zertifikat wurde archiviert. Es löst keine Benachrichtigungen aus."),
    "restored": ("success", "Zertifikat ist wieder aktiv."),
    "deleted": ("success", "Zertifikat wurde gelöscht."),
    "target_added": ("success", "Ziel wurde eingetragen. Es wird beim nächsten Lauf geprüft."),
    "target_paused": ("success", "Ziel ist pausiert und wird nicht mehr geprüft."),
    "target_resumed": ("success", "Ziel ist wieder aktiv und wird beim nächsten Lauf geprüft."),
    "target_deleted": ("success", "Ziel wurde gelöscht."),
    "run_started": (
        "success",
        "Die Prüfung läuft im Hintergrund. Das Ergebnis steht nach dem Neuladen der Seite hier.",
    ),
    "run_busy": ("info", "Es läuft bereits eine Prüfung. Bitte später neu laden."),
    "targets_added": (
        "success",
        "Die angekreuzten Adressen sind Ziele. Sie werden beim nächsten Lauf geprüft.",
    ),
    "csr_created": (
        "success",
        "Die Anforderung ist auf dem Server erzeugt. Jetzt bei der CA einreichen.",
    ),
    "request_discarded": ("info", "Die Anforderung ist im Portal verworfen."),
    "feed_revoked": ("success", "Das Kalender-Abo ist beendet; der Link liefert nichts mehr."),
    "scan_none": (
        "info",
        "Nichts zu übernehmen: Die Adressen liefern kein Zertifikat mehr aus, oder es steht schon"
        " im Inventar.",
    ),
}


# Übersicht: Zeilen je Seite (seit 1.24.0 Seiten statt "Weitere anzeigen", gleiche Größe).
LIST_PAGE_SIZE = 200


ViewerDep = SessionDep


def _sanitize_filename(name: str | None) -> str | None:
    if not name:
        return None
    base = name.replace("\\", "/").rsplit("/", 1)[-1].strip()
    return base[:255] or None


def _query_without(query: Mapping[str, str], key: str) -> str:
    """Query-String ohne einen Parameter (z. B. zum Entfernen eines Filters)."""
    remaining = {k: v for k, v in query.items() if k != key}
    return "?" + urlencode(remaining) if remaining else ""


def _metadata_from_form(form: FormData) -> dict[str, str]:
    return {name: _form_str(form.get(name)) for name in METADATA_COLUMNS}
