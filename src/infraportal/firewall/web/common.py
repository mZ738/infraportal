"""Gemeinsame Hilfen der Web-Oberfläche: Sitzungen, Middleware, Formulare."""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable
from pathlib import Path

from fastapi import Request
from starlette.exceptions import HTTPException as StarletteHTTPException

from ...config import SYSTEMS_APP
from ...ui.kit import SessionDep, may_write_in
from ...ui.kit import form_str as _form_str  # noqa: F401 - Wiederexport für app.py und rules.py
from ..models import RuleMatch, ServerRecord, net_locked, nets_locked

logger = logging.getLogger(__name__)

_PACKAGE_DIR = Path(__file__).parent.parent
# Nur Formulare, keine Datei-Uploads. Notizen bis 20 000 Zeichen: UTF-8 (bis 4 Byte) und
# URL-Kodierung (bis Faktor 3) ergeben im ungünstigsten Fall 240 KB für dieses eine Feld.
_MAX_BODY_BYTES = 512 * 1024
_FORM_PART_BYTES = 256 * 1024
_SAFE_FILENAME = re.compile(r"[^A-Za-z0-9._-]+")
# Übersicht: höchstens so viele Zeilen je Tabelle rendern, "Weitere anzeigen" erhöht in Schritten.
LIST_PAGE_SIZE = 200
"""Zeilen je Seite der Übersicht (seit 1.24.0 Seiten statt "Weitere anzeigen")."""


def require_systems_write(request: Request) -> None:
    """Stammdaten der Server ändert hier nur, wer es auch in Server / Systeme darf."""
    if not may_write_in(request, SYSTEMS_APP):
        raise StarletteHTTPException(status_code=403)


_FLASH_MESSAGES: dict[str, tuple[str, str]] = {
    "server_added": ("success", "Server wurde angelegt."),
    "bulk_saved": ("success", "Sammeländerung gespeichert."),
    "server_saved": ("success", "Änderungen am Server wurden gespeichert."),
    "server_deleted": ("success", "Server und seine Regeln wurden gelöscht."),
    "net_added": ("success", "Client-Netz wurde angelegt."),
    "net_saved": ("success", "Änderungen am Client-Netz wurden gespeichert."),
    "net_deleted": ("success", "Client-Netz und seine Regeln wurden gelöscht."),
    "rules_saved": ("success", "Regeln wurden gespeichert."),
    "rule_saved": ("success", "Regel wurde gespeichert."),
    "rules_unchanged": ("info", "Es gab nichts zu speichern."),
    "rules_saved_ticket": ("success", "Regeln wurden gespeichert und das Ticket wurde angelegt."),
    "rules_saved_no_ports": (
        "info",
        "Regeln wurden gespeichert. Es sind keine neuen Ports dabei, deshalb gibt es kein Ticket.",
    ),
    "rules_saved_ticket_failed": (
        "error",
        "Regeln wurden gespeichert, das Ticket aber nicht angelegt.",
    ),
    "rules_saved_pat_required": (
        "error",
        "Regeln wurden gespeichert, das Ticket aber nicht angelegt: Dafür brauchst du ein eigenes"
        " Zugriffstoken für Azure DevOps.",
    ),
    "rules_ticket_created": ("success", "Das Ticket wurde angelegt."),
    "pat_required": (
        "error",
        "Kein Ticket angelegt: Dafür brauchst du ein eigenes Zugriffstoken für Azure DevOps.",
    ),
    "rules_ticket_failed": ("error", "Das Ticket wurde nicht angelegt."),
    "rules_ticket_discarded": ("info", "Das offene Ticket wurde verworfen."),
    "rule_deleted": ("success", "Regel wurde gelöscht."),
    "all_rules_deleted": ("success", "Alle Regeln des Servers wurden gelöscht."),
    "port_confirmed": ("success", "Die Regel ist als offen bestätigt."),
    "port_checked": ("info", "Geprüft; das Ergebnis steht an der Regel."),
    "rules_confirmed": ("success", "Die Regeln sind bestätigt."),
    "confirm_none": ("info", "Nichts bestätigt: Es war keine Regel angekreuzt."),
    "confirm_changed": (
        "info",
        "Nicht alles bestätigt: Mindestens eine Regel wurde inzwischen geändert oder gelöscht.",
    ),
    "finding_accepted": ("success", "Der Befund ist akzeptiert."),
    "finding_reopened": ("success", "Der Befund steht wieder unter „Auffällig“."),
    "finding_changed": ("info", "Die Regel hat sich inzwischen geändert, bitte neu ansehen."),
    "lookup_not_found": ("info", "Kein Server mit genau diesem Namen gefunden; Suchergebnisse:"),
}

TICKET_FAILED = frozenset({"rules_saved_ticket_failed", "rules_ticket_failed"})
"""Meldungen, an die die Seite den Grund aus Azure DevOps hängt (``devopstickets.explain``)."""


ViewerDep = SessionDep


def unlocked(server: ServerRecord) -> ServerRecord:
    """Seit 4.7.0: 403, wenn ein auf Sachgebiete Eingeschränkter ein Client-Netz, seine Regeln
    oder Tickets ändern will. Er liest es nur (``teamscope.CLIENT_NET``); ohne diese Prüfung
    wiese erst der Trigger der Datenbank die Änderung ab."""
    if net_locked(server):
        raise StarletteHTTPException(status_code=403)
    return server


def require_net_create() -> None:
    """403: Ein Client-Netz legt nur an, wer nicht auf Sachgebiete eingeschränkt ist."""
    if nets_locked():
        raise StarletteHTTPException(status_code=403)


def _link_addresses(matches: Iterable[RuleMatch]) -> set[str]:
    """Adressen, die in Quelle/Ziel der Regeln erscheinen (für die Verlinkung bekannter Server)."""
    return {
        address
        for match in matches
        for address in (match.rule.peer, match.rule.server_ip or match.server.ip_address)
    }
