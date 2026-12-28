"""SAP: was die Module der Oberfläche von create_app bekommen."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from fastapi import Request
from fastapi.responses import Response

from ...audit import AuditLog
from ...followups import Followups
from ..config import SapSettings
from ..repository import SapRepository


@dataclass(frozen=True)
class SapContext:
    """Dienste und Helfer aus create_app; jedes Modul nimmt sich, was es braucht."""

    config: SapSettings
    repository: SapRepository
    audit: AuditLog | None
    followups: Followups | None
    render: Callable[..., Response]
    """(request, Vorlage, Sitzung, status_code=…, **Kontext) → Seite der Anwendung."""
    local_datetime: Callable[[datetime], str]
    """Zeitpunkt in der Zeitzone des Portals."""
    servers: Callable[[Request, set[str]], dict[str, int]]
    """Host → Server in „Server / Systeme“; leer ohne Anbindung oder ohne Recht dort."""
    known: Callable[[str], str]
    """Die SID, wenn sie die Form einer SID hat, sonst 404."""
