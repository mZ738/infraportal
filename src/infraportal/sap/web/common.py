"""SAP: Konstanten und Hilfsfunktionen der Oberfläche."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from pathlib import Path

from ...config import SAP_APP
from ...followups import Gone
from ...hostnames import short_name
from ..models import SapSystem

logger = logging.getLogger("infraportal.sap.web")
PREFIX = f"/{SAP_APP}"
_PACKAGE_DIR = Path(__file__).parent.parent
_MAX_BODY_BYTES = 16 * 1024
_SID = re.compile(r"[A-Z][A-Z0-9]{2}")
_FLASH = {
    "saved": ("success", "Gespeichert."),
    "deleted": (
        "success",
        "Das SAP-System ist entfernt. Meldet das Skript es weiter, legt der"
        " nächste Bericht es neu an.",
    ),
}
DAY_CHOICES = (7, 14, 30, 90)
JOB_HISTORY_DAYS = 14
CLIENT = re.compile(r"[0-9]{3}")
"""Mandant: drei Ziffern."""
MAX_FINDINGS = 200
ServerRefs = Callable[[], list[tuple[int, str, str]]]
"""Server aus „Server / Systeme“: Nummer, Name, FQDN."""


def match_servers(hosts: set[str], refs: list[tuple[int, str, str]]) -> dict[str, int]:
    """Host einer Datenbank → Server im Portal: erst der volle Name, dann der Kurzname, wenn
    er eindeutig ist. Mehrdeutiges wird nicht geraten."""
    full: dict[str, int] = {}
    short: dict[str, list[int]] = {}
    for system_id, name, fqdn in refs:
        for value in (name, fqdn):
            if value:
                full.setdefault(value.casefold(), system_id)
                ids = short.setdefault(short_name(value), [])
                if system_id not in ids:
                    ids.append(system_id)
    found: dict[str, int] = {}
    for host in hosts:
        if host.casefold() in full:
            found[host] = full[host.casefold()]
        elif len(short.get(short_name(host), ())) == 1:
            found[host] = short[short_name(host)][0]
    return found


def gone(system: SapSystem) -> Gone:
    return Gone("sap", system.id, system.sid, system.team)
