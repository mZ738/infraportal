"""Zurück zur Seite, von der aus eine einzelne Regel bearbeitet oder gelöscht wurde.

Eine Regel steht an vielen Stellen: am eigenen Server, beim Gegenstück, in der Netzsuche, der
Matrix, der Portprüfung, dem Regel-Check und in der Server-Akte. Die Verweise dort geben ihre Seite
als ``back`` mit; nur die hier genannten Seiten gelten."""

from __future__ import annotations

import re
from urllib.parse import parse_qsl, urlencode, urlsplit

from fastapi import Request

from ...config import FIREWALL_APP, SYSTEMS_APP
from ...devopstickets import REASON_PARAM
from ..models import ServerRecord

_MAX_LENGTH = 1500
_FIREWALL = f"/{FIREWALL_APP}"
_SERVER = re.compile(rf"{_FIREWALL}/servers/(\d{{1,9}})")
_PAGES = re.compile(
    rf"{_FIREWALL}/(?:servers/\d{{1,9}}(?:/rules/confirm)?|matrix|ports|regelcheck)?"
    rf"|/{SYSTEMS_APP}/systems/\d{{1,9}}"
)
_DROPPED = frozenset({"msg", REASON_PARAM, "dns", "back"})
"""Meldungen der letzten Aktion gehören nicht zur Seite."""


def _split(value: str) -> tuple[str, list[tuple[str, str]]] | None:
    if len(value) > _MAX_LENGTH:
        return None
    parts = urlsplit(value)
    if parts.scheme or parts.netloc or not _PAGES.fullmatch(parts.path):
        return None
    query = [(k, v) for k, v in parse_qsl(parts.query) if k not in _DROPPED]
    return parts.path, query


def clean(value: str) -> str:
    """Die Seite samt ihren Filtern oder leer, wenn sie nicht zu den bekannten gehört."""
    found = _split(value)
    if found is None:
        return ""
    path, query = found
    return path + ("?" + urlencode(query) if query else "")


def here(request: Request) -> str:
    """Die aktuelle Seite als ``back``; leer auf Seiten, zu denen es kein Zurück gibt."""
    return clean(request.url.path + (f"?{request.url.query}" if request.url.query else ""))


def target(back: str, server: ServerRecord, rule_id: int | None = None, msg: str = "") -> str:
    """Vollständiger Pfad nach dem Speichern, Löschen (``rule_id`` leer) oder Abbrechen.

    Ohne bekannte Seite geht es zum Server der Regel."""
    path, query = _split(back) or (f"{_FIREWALL}/servers/{server.id}", [])
    if msg:
        query = [*query, ("msg", msg)]
    return path + ("?" + urlencode(query) if query else "") + _anchor(path, server, rule_id)


def _anchor(path: str, server: ServerRecord, rule_id: int | None) -> str:
    if path.startswith(f"/{SYSTEMS_APP}/"):
        return "#firewall"
    if rule_id is not None:
        return f"#rule-{rule_id}"
    if path == f"{_FIREWALL}/matrix":
        return "#auswahl"
    if own := _SERVER.fullmatch(path):
        return "#rules" if int(own.group(1)) == server.id else "#referencing"
    return ""
