"""Sitzung der Anfrage nachschlagen und Anmeldung am AD."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import TypedDict

from fastapi import Request

from ..adauth import AdLogin
from ..audit import ACTOR_SYSTEM, AuditLog
from ..config import Settings
from ..db import utc_now
from ..repository import (
    LOGIN_AD_NAME,
    LOGIN_DISABLED,
    LOGIN_OK,
    ROLE_ADMIN,
    AdAccountNameError,
    Repository,
    Session,
    User,
)
from .common import _SESSION_STATE_KEY, _client_ip, session_cookie_name


class Origin(TypedDict):
    """Herkunft einer neuen Sitzung, passend zu Repository.create_session."""

    ip: str
    user_agent: str


@dataclass(frozen=True)
class Sessions:
    local_first: Callable[[str], bool]
    ad_sign_in: Callable[[str, str], tuple[User | None, str, str]]
    origin: Callable[[Request], Origin]
    current_session: Callable[[Request], Session | None]


def create_sessions(
    settings: Settings,
    repository: Repository,
    audit: AuditLog,
    ad_login: AdLogin | None,
    idle_limit: timedelta,
) -> Sessions:
    def local_first(name: str) -> bool:
        """Ein Name ohne Domäne meldet lokal an, wenn es dieses Konto lokal gibt und es das darf;
        typisch der Notfall-Admin. Alle anderen gehen ans AD."""
        role = repository.local_role(name.strip())
        return role is not None and settings.ad_login.local_allowed(role == ROLE_ADMIN)

    def ad_sign_in(name: str, password: str) -> tuple[User | None, str, str]:
        """Anmeldung mit dem AD-Konto; legt den Portal-Benutzer an oder verknüpft ihn.

        Dritter Wert: Ursache bei „AD nicht erreichbar“ fürs Änderungsprotokoll (seit 1.27.1).
        """
        assert ad_login is not None  # noqa: S101 - nur aufgerufen, wenn an
        result = ad_login.authenticate(name, password)
        if result.identity is None:
            return None, f"AD: {result.reason}", result.detail
        identity = result.identity
        try:
            # Über den AD-Kontonamen nur verknüpfen, wenn er eindeutig ist: bei genau einer Domäne.
            user, how = repository.user_for_ad(
                identity.sid,
                identity.sam,
                identity.domain,
                link_by_name=len(settings.ad_login.domains) == 1,
                display_name=identity.display_name,
                groups=identity.groups,
            )
        except AdAccountNameError:
            return None, f"AD: {LOGIN_AD_NAME}", ""
        except ValueError:
            return None, LOGIN_DISABLED, ""
        if how == "angelegt":
            audit.record(
                ACTOR_SYSTEM, "", "Benutzer anlegen", target=f"{user.username} (AD, ohne Rechte)"
            )
        elif how == "verknüpft":
            audit.record(
                ACTOR_SYSTEM,
                "",
                "AD-Konto verknüpfen",
                target=f"{user.username}: {identity.domain}\\{identity.sam}",
            )
        return user, LOGIN_OK, ""

    def origin(request: Request) -> Origin:
        """Herkunft einer neuen Sitzung, nur für die Übersicht der Sitzungen."""
        return {"ip": _client_ip(request), "user_agent": request.headers.get("user-agent", "")}

    def current_session(request: Request) -> Session | None:
        """Sitzung der Anfrage, je Anfrage nur einmal nachgeschlagen (seit 1.44.0).

        Die Gates, der AccessGuard und die Seite fragen alle danach; lookup_session prüft
        fällige AD-Sitzungen per LDAP nach. Geteilt wird über scope["state"], das Mount und
        SessionGate nur flach kopieren.
        """
        state = request.scope.setdefault("state", {})
        if _SESSION_STATE_KEY not in state:
            state[_SESSION_STATE_KEY] = lookup_session(request)
        return state[_SESSION_STATE_KEY]

    def lookup_session(request: Request) -> Session | None:
        token = request.cookies.get(session_cookie_name(settings.cookie_secure))
        if not token or len(token) > 128:
            return None
        session = repository.get_session(token, idle=idle_limit)
        if session is None or ad_login is None or not session.via_ad:
            return session
        every = settings.ad_login.recheck_minutes
        checked = session.ad_checked_at
        if not every or checked is None or utc_now() - checked < timedelta(minutes=every):
            return session
        # Konto im AD deaktiviert oder aus der Zugangsgruppe genommen: Sitzung endet. Antwortet
        # das AD nicht, läuft sie weiter und wird beim nächsten Aufruf erneut geprüft.
        groups = ad_login.allowed_groups(session.user.ad_sid or "", session.user.ad_domain)
        if groups:
            repository.mark_ad_checked(token)
            repository.set_ad_groups(session.user.username, groups)
        elif groups is not None:
            repository.delete_session(token)
            audit.record(
                ACTOR_SYSTEM,
                "",
                "Sitzung beenden",
                target=f"{session.user.username}: kein Zugang mehr laut AD",
            )
            return None
        return session

    return Sessions(
        local_first=local_first,
        ad_sign_in=ad_sign_in,
        origin=origin,
        current_session=current_session,
    )
