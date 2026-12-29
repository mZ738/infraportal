"""AD-Berechtigungen: was die Module der Oberfläche von create_app bekommen."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass

from fastapi.responses import Response
from starlette.datastructures import FormData

from ...audit import AuditLog
from ...db import Database
from ...integrations.ldap.settings import AdSettings
from ..orders import OrderService
from ..repository import AdRepository


@dataclass(frozen=True)
class AdpermContext:
    """Dienste und Helfer aus create_app; jedes Modul nimmt sich, was es braucht."""

    ad: AdSettings
    database: Database
    repository: AdRepository
    service: OrderService
    render: Callable[..., Response]
    """(request, Vorlage, Sitzung, status_code=…, **Kontext) → Seite der Anwendung."""
    read_form: Callable[..., AbstractAsyncContextManager[FormData]]
    """Formular lesen und das CSRF-Token prüfen (request, Sitzung, max_files=…)."""
    ad_account: Callable[[int], str]
    """AD-Kontoname eines Portal-Benutzers (StartUser)."""
    audit: AuditLog | None
