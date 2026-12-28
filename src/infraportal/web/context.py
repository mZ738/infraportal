"""Was die Module der Portal-Oberfläche von create_app bekommen."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse, Response

from ..adauth import AdLogin
from ..audit import AuditLog
from ..backgrounds import BackgroundStore
from ..certificates.repository import Repository as CertificateRepository
from ..config import Settings
from ..db import Database
from ..devopsaccounts import DevopsAccount
from ..firewall.repository import Repository as FirewallRepository
from ..repository import Repository, Session, User
from ..runtime_settings import SettingsStore
from ..security import AccountPace, LoginThrottle, OncePer
from ..suggestions import SuggestionStore
from ..ui.kit import Render
from .common import SettingsHost
from .sessions import Origin


class SetCookie(Protocol):
    """Cookie setzen (Pfad, Secure und SameSite aus den Einstellungen)."""

    def __call__(self, response: Response, name: str, value: str, max_age: int) -> None: ...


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
class PortalContext:
    """Dienste und Helfer aus create_app; jedes Modul nimmt sich, was es braucht."""

    settings: Settings
    """Einstellungen dieses Starts."""
    host: SettingsHost | None
    """Das Programm um die Anwendung; ohne es gibt es keine Seite Einstellungen."""
    database: Database
    repository: Repository
    audit: AuditLog
    settings_store: SettingsStore
    backgrounds: BackgroundStore
    suggestion_store: SuggestionStore
    certificate_repository: CertificateRepository
    firewall_repository: FirewallRepository
    setup_file: Path
    started_at: datetime
    ad_login: AdLogin | None
    login_throttle: LoginThrottle
    ad_throttle: LoginThrottle
    ip_throttle: LoginThrottle
    account_pace: AccountPace
    """Weicher Zähler je lokalem Konto über alle Adressen."""
    throttle_notes: OncePer
    password_checks: asyncio.Semaphore
    certificates_app: FastAPI | None
    firewall_app: FastAPI | None
    ad_app: FastAPI | None
    systems_app: FastAPI | None
    software_app: FastAPI | None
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
    set_cookie: SetCookie
    origin: Callable[[Request], Origin]
    app_of: Callable[[str], str | None]
    local_first: Callable[[str], bool]
    ad_sign_in: Callable[[str, str], tuple[User | None, str, str]]
    devops_account: Callable[[int], DevopsAccount | None] | None = None
    """Eigenes Zugriffstoken einer Person für Azure DevOps (seit 4.2.0); None ohne
    eingerichtete Anbindung."""
