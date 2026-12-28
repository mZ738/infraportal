"""Schwachstellen: was die Module der Oberfläche von create_app bekommen."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from fastapi import Request
from fastapi.responses import Response

from ...repository import Session
from ..config import VulnerabilitySettings
from ..repository import VulnerabilityRepository
from ..sync import VulnerabilitySync


@dataclass(frozen=True)
class VulnerabilitiesContext:
    """Dienste und Helfer aus create_app; jedes Modul nimmt sich, was es braucht."""

    config: VulnerabilitySettings
    repository: VulnerabilityRepository
    sync: VulnerabilitySync
    render: Callable[..., Response]
    """(request, Vorlage, Sitzung, status_code=…, **Kontext) → Seite der Anwendung."""
    note: Callable[[Request, Session, str, str, str], None]
    """Eintrag im Änderungsprotokoll: (request, Sitzung, Aktion, Ziel, Ergebnis)."""
    local_datetime: Callable[[datetime], str]
    """Zeitpunkt in der Zeitzone des Portals."""
