"""Benachrichtigungen: was ihre Seiten vom Portal bekommen.

Die Seiten hängen im Portal selbst (``/account/notifications``, ``/admin/notifications``), nicht
in einer eigenen Unteranwendung. Was sie dafür brauchen, reicht ``web.app.create_app`` hier
herein; die Oberfläche des Portals importiert dieses Paket also nicht.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Protocol

from fastapi import Request
from fastapi.responses import RedirectResponse

from ...audit import AuditLog
from ...config import Settings
from ...db import Database
from ...repository import Session
from ...suggestions import SuggestionStore
from ...ui.kit import Render
from ..overview import PersonalSources


class ReadForm(Protocol):
    """Formular (ohne Dateien) als Text je Feld, nach geprüftem CSRF-Token."""

    def __call__(
        self,
        request: Request,
        expected_csrf: str | None,
        *,
        max_fields: int = ...,
        max_part_size: int = ...,
    ) -> Awaitable[dict[str, str]]: ...


@dataclass(frozen=True)
class NotificationsContext:
    """Dienste und Helfer des Portals; jedes Modul nimmt sich, was es braucht."""

    settings: Settings
    """Einstellungen dieses Starts."""
    database: Database
    audit: AuditLog
    suggestion_store: SuggestionStore
    current_session: Callable[[Request], Session | None]
    """Sitzung der Anfrage, je Anfrage einmal nachgeschlagen."""
    admin_session: Callable[[Request], Session | None]
    """Sitzung eines Admins; None ohne Anmeldung, 403 für alle anderen."""
    render: Render
    """Seite des Portals rendern (Benutzer, CSRF-Token, Leiste, Meldung)."""
    read_form: ReadForm
    """Formular lesen, nachdem das CSRF-Token geprüft ist."""
    redirect: Callable[[str], RedirectResponse]
    login_redirect: Callable[[str | None], RedirectResponse]
    personal: PersonalSources = field(default_factory=PersonalSources)
    """Beobachtetes und eigenes Zugriffstoken für den Reiter „Was bekomme ich?“."""
