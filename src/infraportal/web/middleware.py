"""Was vor jeder Seite steht: Passwortänderung, Rechte je Rolle, Anmeldung je Anwendung."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

from fastapi import Request
from fastapi.responses import RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .. import teamscope
from ..api import API_PREFIX
from ..audit import AUDIT_IP_KEY, AUDIT_RECORDED_KEY, AuditLog, api_actor
from ..repository import Session
from ..scope import NAV_SCOPE_KEY, SESSION_SCOPE_KEY, PortalNav
from .common import (
    _PASSWORD_CHANGE_PATHS,
    _SAFE_METHODS,
    _SELF_AUDITED_PATHS,
    _STATIC_PREFIX,
    PASSWORD_CHANGE_TARGET,
    _client_ip,
    assignee_post,
    control_post,
    leader_post,
    own_account_post,
    reader_post,
)
from .read_only_posts import READ_ONLY_POSTS


class PasswordChangeGate:
    """Muss ein Benutzer sein Passwort ändern, führt jede Seite zur Konto-Seite.

    Sitzt vor allen Anwendungen wie der AccessGuard, damit keine Seite durchrutscht. Die API
    (Token statt Sitzung) und die statischen Dateien bleiben unberührt.
    """

    def __init__(
        self, app: ASGIApp, *, current_session: Callable[[Request], Session | None]
    ) -> None:
        self._app = app
        self._current_session = current_session

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get("path", "")
        if (
            scope["type"] != "http"
            or path in _PASSWORD_CHANGE_PATHS
            or path.startswith(_STATIC_PREFIX + "/")
            or path == API_PREFIX
            or path.startswith(API_PREFIX + "/")
        ):
            await self._app(scope, receive, send)
            return
        session = await run_in_threadpool(self._current_session, Request(scope, receive))
        # Wer sich mit dem AD-Konto angemeldet hat, ändert sein Passwort im AD, nicht hier.
        if session is not None and session.user.must_change_password and not session.via_ad:
            await RedirectResponse(PASSWORD_CHANGE_TARGET, status_code=303)(scope, receive, send)
            return
        await self._app(scope, receive, send)


class TeamScopeGate:
    """Seit 3.45.0: Ist der angemeldete Benutzer auf Sachgebiete eingeschränkt, gilt das für die
    ganze Anfrage (teamscope.py): Jede Datenbankverbindung sieht dann nur seine Einträge.

    Sitzt vor allen Anwendungen und Portalseiten. Die API (Token statt Sitzung), Admins und
    nicht eingeschränkte Benutzer bleiben unberührt.
    """

    def __init__(
        self, app: ASGIApp, *, current_session: Callable[[Request], Session | None]
    ) -> None:
        self._app = app
        self._current_session = current_session

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get("path", "")
        if (
            scope["type"] != "http"
            or path.startswith(_STATIC_PREFIX + "/")
            or path == API_PREFIX
            or path.startswith(API_PREFIX + "/")
        ):
            await self._app(scope, receive, send)
            return
        session = await run_in_threadpool(self._current_session, Request(scope, receive))
        teams = session.user.teams if session is not None and not session.user.is_admin else None
        if teams is None:
            await self._app(scope, receive, send)
            return
        token = teamscope.activate(teams)
        try:
            await self._app(scope, receive, send)
        finally:
            teamscope.reset(token)


class AccessGuard:
    """Für jede schreibende Anfrage: Nur-Lesen abweisen und im Änderungsprotokoll festhalten.

    Sitzt vor allen Anwendungen, damit neue Seiten automatisch mitgeschützt sind. Protokolliert
    werden Methode und Pfad, nie die Anfrage selbst: Dort stehen Passwörter und Zertifikate.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        current_session: Callable[[Request], Session | None],
        audit: AuditLog,
        denied: Callable[[Request, Session], Response],
        app_of: Callable[[str], str | None] = lambda _path: None,
    ) -> None:
        self._app = app
        self._current_session = current_session
        self._audit = audit
        self._denied = denied
        self._app_of = app_of

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] in _SAFE_METHODS:
            await self._app(scope, receive, send)
            return
        path = scope["path"]
        if path in _SELF_AUDITED_PATHS or path in READ_ONLY_POSTS:
            await self._app(scope, receive, send)
            return
        request = Request(scope, receive)
        ip = _client_ip(request)
        action = f"{scope['method']} {path}"
        is_api = path == API_PREFIX or path.startswith(API_PREFIX + "/")
        session = None if is_api else await run_in_threadpool(self._current_session, request)
        # In einer Anwendung zählt die Rolle dort, sonst die allgemeine.
        app_id = self._app_of(path)
        if session is not None and (
            (app_id is not None and not session.user.can_use(app_id))
            or (
                not (session.user.within(app_id) if app_id else session.user).can_write
                and not assignee_post(path)
                and not control_post(path)
                and not reader_post(path)
                and not own_account_post(path)
                and not leader_post(path, session.user.lead_teams)
            )
        ):
            await run_in_threadpool(
                self._audit.record, session.user.username, ip, action, outcome="abgewiesen"
            )
            denied = await run_in_threadpool(self._denied, request, session)
            await denied(scope, receive, send)
            return

        status = 0
        # Geteilt mit der Anwendung dahinter (Mount kopiert den Scope nur flach): Sie liest die
        # Adresse und meldet, wenn sie selbst einen fachlichen Eintrag geschrieben hat.
        state = scope.setdefault("state", {})
        state[AUDIT_IP_KEY] = ip

        async def capture(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        await self._app(scope, receive, capture)
        # Ohne Anmeldung leitet das Portal nur weiter; /admin schreibt eigene Einträge.
        if path.startswith("/admin/") or status == 404 or not (is_api or session):
            return
        if is_api and status in (401, 429):
            # Ohne gültiges Token ist es keine Aktion des API-Tokens. Bis 2.7.0 schrieb jeder
            # solche Aufruf eine Zeile, ohne Obergrenze; die Drosselung protokolliert selbst.
            return
        if state.get(AUDIT_RECORDED_KEY) and status < 400:
            return  # Die Anwendung hat die Aktion selbst und lesbarer festgehalten.
        actor = api_actor(request) if is_api else session.user.username if session else ""
        outcome = "ok" if status < 400 else f"HTTP {status}"
        await run_in_threadpool(self._audit.record, actor, ip, action, outcome=outcome)


class SessionGate:
    """Anmeldung vor einem Modul: ohne Sitzung auf die Anmeldeseite, sonst Sitzung im Scope."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        path: str,
        app_id: str,
        current_session: Callable[[Request], Session | None],
        login_redirect: Callable[[str | None], Response],
        nav_for: Callable[[Session, str | None], PortalNav],
        no_access: Callable[[Request, Session], Response],
    ) -> None:
        self._app = app
        self._path = path
        self._app_id = app_id
        self._current_session = current_session
        self._login_redirect = login_redirect
        self._nav_for = nav_for
        self._no_access = no_access

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        request = Request(scope, receive)
        session = await run_in_threadpool(self._current_session, request)
        if session is None:
            if request.method in {"GET", "HEAD"}:
                query = request.url.query
                target = request.url.path + (f"?{query}" if query else "")
            else:
                target = self._path + "/"
            await self._login_redirect(target)(scope, receive, send)
            return
        if not session.user.can_use(self._app_id):
            no_access = await run_in_threadpool(self._no_access, request, session)
            await no_access(scope, receive, send)
            return
        # Die Seiten der Anwendung sehen den Benutzer mit seiner Rolle in dieser Anwendung.
        inner = {
            **scope,
            SESSION_SCOPE_KEY: replace(session, user=session.user.within(self._app_id)),
            # Im Threadpool: Die Leiste liest Abos und Hintergründe aus der Datenbank (bis 3.70.x
            # im Event-Loop, bei jeder Anfrage an eine Anwendung).
            NAV_SCOPE_KEY: await run_in_threadpool(self._nav_for, session, self._app_id),
        }
        await self._app(inner, receive, send)
