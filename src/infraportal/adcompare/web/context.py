"""AD-Vergleich: was die Module der Oberfläche von create_app bekommen."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from fastapi import Request
from fastapi.responses import Response

from ...audit import AuditLog
from ...config import Settings
from ...db import Database
from ...integrations.azuredevops.client import WorkItemClient
from ...integrations.ldap.directory import SearchDirectory
from ...repository import Session
from ..targets import TargetStore
from .common import GroupResult, Side, UserResult

if TYPE_CHECKING:
    from .targets import TargetView


@dataclass(frozen=True)
class AdcompareContext:
    """Dienste und Helfer aus create_app; jedes Modul nimmt sich, was es braucht."""

    settings: Settings
    lookup: SearchDirectory
    configured: bool
    """AD-Zugang eingerichtet (oder ein Verzeichnis übergeben)."""
    domain_known: Callable[[str], bool]
    """Ob die (bereinigte) Domäne zur Auswahl steht; nur dann fragt die Anwendung das AD."""
    read: Callable[[str, str], Side]
    """(Begriff, Domäne) → der Benutzer mit seinen Gruppen, wie in den AD-Berechtigungen gesucht."""
    users: Callable[[Mapping[str, str]], UserResult]
    groups: Callable[[Mapping[str, str]], GroupResult]
    note: Callable[[Request, Session, str, list[str]], None]
    """(Anfrage, Sitzung, Aktion, Beschriftungen) → Eintrag im Änderungsprotokoll, nur mit
    mindestens einer Beschriftung; in den Modulen ``log``."""
    page: Callable[..., Response]
    """(Anfrage, Sitzung, Vorlage, Ergebnis, Abgleich) → Seite „Benutzer“ oder „Gruppen“."""
    render: Callable[..., Response]
    """(Anfrage, Sitzung, Vorlage, status_code=…, **Werte) → Seite der Sollvorlagen."""
    audit: AuditLog | None = None
    database: Database | None = None
    store: TargetStore | None = None
    """Sollvorlagen (seit 3.69.0); None ohne Datenbank."""
    work_items: WorkItemClient | None = None
    ticket_client: Callable[[int], WorkItemClient | None] = lambda user_id: None
    """Zugang der Person zu Azure DevOps (Benutzer-ID), mit dem sie Tickets anlegt: nur ihr
    eigenes Token, sonst ``OwnTokenRequired``. None nur ohne Portal (der gemeinsame)."""
    has_pat: Callable[[int], bool] = lambda user_id: True
    """Ob die Person ein eigenes Zugriffstoken hinterlegt hat; ohne zeigt die Seite den Hinweis
    schon vor dem Absenden."""
    target_view: Callable[[Sequence[str], Any], TargetView] | None = None
    """Abgleich des einen gefundenen Benutzers mit den gewählten Vorlagen; None ohne Datenbank."""
    domains: Callable[[], list[tuple[str, str]]] = list
    """Domänen zur Auswahl: (Domäne, Beschriftung)."""
