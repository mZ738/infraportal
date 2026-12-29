"""Gemeinsamer Unterbau der Anwendungen (seit 1.42.0).

Bis 1.41 stand das Folgende in jeder der fünf Anwendungen einzeln, mit kleinen Abweichungen:
Sicherheits-Header, Begrenzung der Anfragegröße und die Frage, ob ein Benutzer eine andere
Anwendung sieht. Seit 1.44.0 kommen die Vorlagen-Umgebung, die Fehlerseite, der gemeinsame Teil
jeder Seite und das Lesen einfacher Formulare dazu. Eine neue Anwendung ruft
``make_templates``, ``install_security`` und ``install_error_page`` auf.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractAsyncContextManager, contextmanager
from datetime import datetime, tzinfo
from pathlib import Path
from typing import Annotated, Protocol

from fastapi import Depends, FastAPI, Request
from fastapi.responses import Response
from fastapi.templating import Jinja2Templates
from markupsafe import escape
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import FormData, MutableHeaders
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .. import fielderrors, people, team_term
from ..audit import AUDIT_IP_KEY, AUDIT_RECORDED_KEY, Pending, pending
from ..db import Database
from ..repository import Session
from ..scope import NAV_SCOPE_KEY, SESSION_SCOPE_KEY
from ..security import tokens_equal

# Was Portal und Anwendungen gleich setzen; die Content-Security-Policy kommt je Ebene dazu.
COMMON_SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Cross-Origin-Opener-Policy": "same-origin",
    # Seit 2.8.1 (ZAP Baseline, 90004): Keine fremde Seite bettet etwas aus dem Portal ein, und
    # das Portal lädt nichts Fremdes.
    "Cross-Origin-Resource-Policy": "same-origin",
    "Cross-Origin-Embedder-Policy": "require-corp",
}
# Seiten des Portals ohne Anmeldung (Anmeldeseite, Hinweise, Fehlerseiten) laden kein Skript.
PORTAL_CSP = (
    "default-src 'none'; style-src 'self'; img-src 'self' data:; "
    "form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
)
# Seiten des Portals nach der Anmeldung (seit 3.17.0): eigene
# Skript-Dateien unter static/, damit Aufklappmenüs und einklappbare Abschnitte dort so
# arbeiten wie in den Anwendungen. Kein Skript-Text in der Seite, nichts Fremdes.
# connect-src 'self' kam mit den Neuigkeiten dazu: news.js lädt die Leiste mit den neuesten
# Beiträgen per POST vom Portal selbst (web/news.py); fremde Adressen bleiben gesperrt.
PORTAL_SESSION_CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
)
# connect-src: Skripte unter static/ dürfen die eigene Anwendung abfragen (Sofortfilter).
APP_CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
)
SECURITY_HEADERS = {"Content-Security-Policy": APP_CSP, **COMMON_SECURITY_HEADERS}


BUSY_MESSAGE = "Gerade viel los, bitte in ein paar Sekunden noch einmal versuchen"
RETRY_AFTER_SECONDS = 5
_SQLITE_BUSY = 5
_SQLITE_LOCKED = 6


def database_busy(exc: BaseException) -> bool:
    """Die Datenbank war länger als ``busy_timeout`` (10 s) belegt (seit 3.45.0).

    Bis 3.44 endete das mit HTTP 500. Erweiterte Fehlercodes tragen den Grundcode im unteren Byte.
    """
    if not isinstance(exc, sqlite3.OperationalError):
        return False
    code = getattr(exc, "sqlite_errorcode", None)
    if isinstance(code, int):
        return code & 0xFF in (_SQLITE_BUSY, _SQLITE_LOCKED)
    return "database is locked" in str(exc)


class BusyDatabaseMiddleware:
    """503 mit ``Retry-After`` statt 500, wenn die Datenbank in einer Middleware belegt war
    (Sitzung lesen, Protokoll schreiben). Was in einer Route geschieht, fängt die Fehlerseite
    (``install_error_page``) mit derselben Antwort ab. Hat die Antwort schon begonnen, bleibt es
    beim Fehler."""

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        started = False

        async def watch(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self._app(scope, receive, watch)
        except sqlite3.OperationalError as exc:
            if started or not database_busy(exc):
                raise
            response = Response(
                BUSY_MESSAGE,
                status_code=503,
                media_type="text/plain; charset=utf-8",
                headers={"Retry-After": str(RETRY_AFTER_SECONDS)},
            )
            await response(scope, receive, send)


class SecurityHeadersMiddleware:
    """Sicherheits-Header für alle Antworten; was weiter innen schon gesetzt ist, bleibt.

    Dieselbe Klasse für das Portal und für jede Anwendung (seit 1.45.0; bis dahin zwei
    Fassungen mit je eigener Liste der Header). Das Portal liegt außen und setzt zusätzlich
    HSTS und die Cache-Regeln der statischen Dateien (``cache_static``); eine Anwendung setzt
    ihre eigene Content-Security-Policy und ``no-store`` für alles außer statischen Dateien.
    Reine ASGI-Middleware: puffert keine Streams.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        csp: str,
        static_prefixes: tuple[str, ...],
        hsts: bool = False,
        cache_static: bool = False,
    ) -> None:
        self._app = app
        self._headers = {"Content-Security-Policy": csp, **COMMON_SECURITY_HEADERS}
        self._static_prefixes = static_prefixes
        self._hsts = hsts
        self._cache_static = cache_static

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        static = scope["path"].startswith(self._static_prefixes)
        # Statische Dateien mit Version in der Adresse (?v=1.23.0) ändern sich nie: ein Jahr
        # cachen. Ohne Version immer nachfragen, sonst bliebe nach einem Update alter Stand.
        versioned = static and b"v=" in scope.get("query_string", b"")

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in self._headers.items():
                    headers.setdefault(name, value)
                if self._hsts:
                    headers.setdefault("Strict-Transport-Security", "max-age=31536000")
                if not static:
                    headers.setdefault("Cache-Control", "no-store")
                elif not self._cache_static:
                    pass  # die Regeln für statische Dateien setzt das Portal außen
                elif versioned and message["status"] == 200:
                    headers.setdefault("Cache-Control", "public, max-age=31536000, immutable")
                elif message["status"] == 200:
                    headers.setdefault("Cache-Control", "no-cache")
                else:
                    headers.setdefault("Cache-Control", "no-store")
            await send(message)

        await self._app(scope, receive, send_with_headers)


class BodySizeLimitMiddleware:
    """Bricht Anfragen ab, deren Body das Limit überschreitet (auch bei Chunked Encoding).

    Greift vor dem Multipart-Parser, sodass auch nicht angemeldete Clients keine großen
    Uploads auf die Platte des Servers schreiben können.
    """

    def __init__(self, app: ASGIApp, max_bytes: int) -> None:
        self._app = app
        self._max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        for name, value in scope.get("headers", []):
            if name == b"content-length":
                try:
                    too_large = int(value) > self._max_bytes
                except ValueError:
                    too_large = True
                if too_large:
                    await _send_plain(send, 413, "Anfrage zu groß")
                    return

        received = 0
        exceeded = False
        response_started = False

        async def limited_receive() -> Message:
            nonlocal received, exceeded
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self._max_bytes:
                    exceeded = True
                    raise _BodyTooLargeError
            return message

        async def tracking_send(message: Message) -> None:
            nonlocal response_started
            # Nach dem Abbruch schickt die Fehlerbehandlung der Anwendung eine 500-Antwort;
            # die verwirft die Middleware und antwortet selbst mit 413 (seit 1.42.0).
            if exceeded:
                return
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self._app(scope, limited_receive, tracking_send)
        except Exception:
            # Der Abbruch kommt je nach Middleware dazwischen auch als ExceptionGroup an.
            if not exceeded:
                raise
        if exceeded and not response_started:
            await _send_plain(send, 413, "Anfrage zu groß")


class _BodyTooLargeError(Exception):
    pass


async def _send_plain(send: Send, status: int, text: str) -> None:
    body = text.encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"text/plain; charset=utf-8"),
                (b"content-length", str(len(body)).encode("ascii")),
                (b"connection", b"close"),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


def install_security(app: FastAPI, prefix: str, max_body_bytes: int, csp: str = APP_CSP) -> None:
    """Sicherheits-Header auf jeder Antwort, ``no-store`` außer für statische Dateien, und die
    Begrenzung der Anfragegröße (auch ohne ``Content-Length``). ``csp`` nur, wo eine Anwendung
    begründet von ``APP_CSP`` abweicht (Dokumentation: ``frame-src 'self'`` für das PDF)."""

    app.add_middleware(SecurityHeadersMiddleware, csp=csp, static_prefixes=(prefix + "/static/",))
    app.add_middleware(BodySizeLimitMiddleware, max_bytes=max_body_bytes)


def sees(request: Request, app_id: str) -> bool:
    """Ob der angemeldete Benutzer die Anwendung ``app_id`` sieht (Querverweise nur dann)."""
    nav = request.scope.get(NAV_SCOPE_KEY)
    return nav is not None and any(a.href.rstrip("/") == f"/{app_id}" for a in nav.apps)


_ERROR_MESSAGES = {
    404: "Nicht gefunden",
    403: "Zugriff verweigert",
    405: "Methode nicht erlaubt",
    503: BUSY_MESSAGE,
}


def datetime_formatter(timezone: tzinfo) -> Callable[[datetime], str]:
    """Zeitpunkt in der Zeitzone des Portals, wie ihn alle Anwendungen zeigen."""

    def local_datetime(value: datetime) -> str:
        return value.astimezone(timezone).strftime("%d.%m.%Y %H:%M")

    return local_datetime


def make_templates(
    package_dir: Path,
    prefix: str,
    timezone: tzinfo,
    *,
    database: Database | None,
    team_choices: Callable[[], list[str]] | None = None,
    task_backlinks: Callable[..., object] | None = None,
) -> Jinja2Templates:
    """Vorlagen einer Anwendung: eigene zuerst, dann die des Portals (``_portalbar.html``,
    ``_form.html``, ``_pager.html``); Feldfehler, Filter ``localdt``, ``prefix`` und
    ``TERM`` (team_term.py) sind gesetzt.

    ``database`` liefert die Namen zu gespeicherten Konten (Filter ``person``, people.py); None nur
    für eine Anwendung ohne Datenbank.

    ``team_choices`` liefert die Vorschläge für das Feld „Sachgebiet“ (``_combo.html``, seit
    3.45.0); ohne bleibt die Liste leer. ``task_backlinks`` liefert „Aufgaben, die hierauf
    verweisen“ für ``_task_backlinks.html`` (seit 3.47.0, ``tasklinks.Backlinks``); ohne die
    Anwendung Aufgaben None, dann gibt es den Abschnitt nicht."""
    templates = Jinja2Templates(
        directory=[package_dir / "templates", package_dir.parent / "templates"]
    )
    fielderrors.install(templates.env)
    people.install(templates.env, database)
    templates.env.globals["TERM"] = team_term.TERM
    templates.env.filters["localdt"] = datetime_formatter(timezone)
    templates.env.globals["prefix"] = prefix
    templates.env.globals["team_choices"] = team_choices or (lambda: [])
    templates.env.globals["task_backlinks"] = task_backlinks
    # Seit 3.57.0: #-Verweise in freien Texten jeder Anwendung (tasklinks.Backlinks.html und
    # .targets, Makros in _refs.html). Ohne das Objekt bleibt der Text Text.
    templates.env.globals["ref_text"] = getattr(task_backlinks, "html", None) or (
        lambda request, text: escape(text or "")
    )
    templates.env.globals["ref_targets"] = getattr(task_backlinks, "targets", None) or (
        lambda request: []
    )
    templates.env.globals["ref_links"] = getattr(task_backlinks, "links", None) or (
        lambda request, text: []
    )
    return templates


def install_error_page(app: FastAPI, templates: Jinja2Templates) -> None:
    """Fehlerseite der Anwendung (``error.html``) für 403, 404, 405 und andere HTTP-Fehler."""

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException) -> Response:
        session = request.scope.get(SESSION_SCOPE_KEY)
        # Im Threadpool, wie jede Seite einer synchronen Route.
        return await run_in_threadpool(
            templates.TemplateResponse,
            request,
            "error.html",
            {
                "status": exc.status_code,
                "message": _ERROR_MESSAGES.get(exc.status_code, "Fehler"),
                "user": session.user if session else None,
                "portal_nav": request.scope.get(NAV_SCOPE_KEY),
            },
            status_code=exc.status_code,
        )

    @app.exception_handler(OverflowError)
    async def number_too_large(request: Request, exc: OverflowError) -> Response:
        """Eine Nummer in der Adresse jenseits von 2^63 fasst SQLite nicht: Die gibt es nicht.

        Bis 2.8.0 endete das mit HTTP 500.
        """
        return await http_error(request, StarletteHTTPException(status_code=404))

    @app.exception_handler(sqlite3.OperationalError)
    async def database_error(request: Request, exc: sqlite3.OperationalError) -> Response:
        if not database_busy(exc):
            raise exc
        response = await http_error(request, StarletteHTTPException(status_code=503))
        response.headers["Retry-After"] = str(RETRY_AFTER_SECONDS)
        return response


def current_session(request: Request) -> Session:
    """Sitzung des Portals; die Anmeldung davor stellt sicher, dass es eine gibt.

    Fehlt sie doch (eine Route außerhalb der Anmeldung eingehängt), ist das 401 und kein
    ``KeyError`` mit 500. Bis 3.70.x hatte jede Anwendung ihre eigene Kopie, 20 davon mit 500.
    """
    session = request.scope.get(SESSION_SCOPE_KEY)
    if not isinstance(session, Session):
        raise StarletteHTTPException(status_code=401)
    return session


# Auf Modulebene, damit FastAPI die Annotation bei ``from __future__ import annotations`` auflöst.
SessionDep = Annotated[Session, Depends(current_session)]


def client_ip(request: Request) -> str:
    """Adresse des Clients, wie sie der AccessGuard des Portals festgehalten hat."""
    state = request.scope.get("state") or {}
    return state.get(AUDIT_IP_KEY) or (request.client.host if request.client else "")


def can_write(request: Request) -> bool:
    """Rolle in dieser Anwendung: „Benutzer“ schreibt, „Nur-Lesen“ nicht."""
    nav = request.scope.get(NAV_SCOPE_KEY)
    return bool(nav is not None and nav.can_write)


def may_write_in(request: Request, app_id: str) -> bool:
    """Schreibrecht der angemeldeten Person in einer anderen Anwendung, für Links dorthin."""
    session = request.scope.get(SESSION_SCOPE_KEY)
    return (
        isinstance(session, Session)
        and session.user.can_use(app_id)
        and session.user.within(app_id).can_write
    )


def require_write(request: Request) -> None:
    if not can_write(request):
        raise StarletteHTTPException(status_code=403)


def flash_message(flash: Mapping[str, tuple[str, str]], key: str) -> tuple[str, str] | None:
    """Die Meldung (Art, Text) zu ``?msg=``, mit dem eingestellten Wort für ein Team."""
    found = flash.get(key)
    return (found[0], team_term.fill(found[1])) if found else None


def page_context(
    request: Request, session: Session | None, flash: Mapping[str, tuple[str, str]]
) -> dict[str, object]:
    """Was jede Seite braucht: Benutzer, CSRF-Token, Leiste, Meldung, Schreibrecht."""
    return {
        "user": session.user if session else None,
        "csrf_token": session.csrf_token if session else None,
        "portal_nav": request.scope.get(NAV_SCOPE_KEY),
        "flash": flash_message(flash, request.query_params.get("msg", "")),
        "can_write": can_write(request),
    }


async def posted(
    request: Request, session: Session, *names: str, max_fields: int = 8
) -> dict[str, str]:
    """Felder eines einfachen Formulars nach geprüftem CSRF-Token; fehlende Felder sind leer."""
    async with request.form(max_files=0, max_fields=max_fields) as form:
        token = form.get("csrf_token")
        if not tokens_equal(token if isinstance(token, str) else "", session.csrf_token):
            raise StarletteHTTPException(status_code=403)
        values = {name: form.get(name) for name in names}
    return {name: value if isinstance(value, str) else "" for name, value in values.items()}


def form_str(value: object) -> str:
    """Ein Formularfeld als Text; eine hochgeladene Datei oder ein fehlendes Feld ist leer."""
    return value if isinstance(value, str) else ""


class Render(Protocol):
    """Seite einer Anwendung rendern: Vorlage, Sitzung, Status und der Kontext der Seite."""

    def __call__(
        self,
        request: Request,
        name: str,
        session: Session | None,
        *,
        status_code: int = 200,
        **context: object,
    ) -> Response: ...


class ReadForm(Protocol):
    """Formular lesen und das CSRF-Token prüfen; schließt hochgeladene Dateien wieder."""

    def __call__(
        self,
        request: Request,
        expected_csrf: str | None,
        *,
        max_files: int = ...,
        max_fields: int = ...,
        max_part_size: int = ...,
    ) -> AbstractAsyncContextManager[FormData]: ...


class Note(Protocol):
    """Fachlicher Eintrag im Änderungsprotokoll: Aktion und Ziel."""

    def __call__(
        self, request: Request, session: Session, action: str, target: str = ""
    ) -> None: ...


@contextmanager
def recorded(
    note: Callable[[Request, Session, str, str], None],
    request: Request,
    session: Session,
    action: str,
    target: str = "",
) -> Iterator[Pending]:
    """Seit 3.71.0: der Eintrag im Änderungsprotokoll in derselben
    Transaktion wie die Aktion im Block.

    Die erste Schreibtransaktion im Block schreibt ihn vor ihrem COMMIT mit; scheitert sie,
    fehlen beide. Ein Fehler im Block lässt den Eintrag weg, wie bisher ``note`` nach der Aktion.
    Schreibt der Block nichts (etwa weil das Ziel schon fehlt), schreibt ``note`` ihn danach wie
    bisher. Das Ziel lässt sich im Block noch setzen (``entry.target``). Wie ``note`` im
    Threadpool aufzurufen; ``action`` und ``target`` stehen so im Protokoll, wie sie hier
    übergeben werden. ``note`` bekommt immer alle vier Argumente, daher genügt auch eine Hülle
    ohne Vorgabe für das Ziel (Monitoring).
    """
    entry = Pending(
        session.user.username, client_ip(request), action, target=target, at_commit=True
    )
    with pending(entry):
        yield entry
    if entry.written:
        request.scope.setdefault("state", {})[AUDIT_RECORDED_KEY] = True
    else:
        note(request, session, action, entry.target)


def no_note(request: Request, session: Session, action: str, target: str = "") -> None:
    """Ohne Änderungsprotokoll (Tests einzelner Router)."""
