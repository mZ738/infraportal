"""Anmeldung am mitgelieferten Grafana über das Portal (seit 3.38.0).

Das Portal ist der OAuth-2.0-Anbieter für Grafanas „Generic OAuth“ (Authorization-Code-Flow mit
PKCE, RFC 6749 und RFC 7636). Ablauf:

1. Grafana schickt den Browser an ``/monitoring/grafana/authorize``. Die Seite liegt in der
   Anwendung Monitoring: Wer dort keinen Zugang hat, kommt nicht weiter.
2. Das Portal prüft Client, Rücksprungadresse und PKCE-Angaben, merkt sich die Anmeldung unter
   einem Code (60 Sekunden, einmal gültig) und schickt den Browser zu Grafana zurück.
3. Grafana tauscht den Code serverseitig gegen ein Zugriffstoken (``/api/v1/monitoring/grafana/
   token``, Client-Secret per Basic Auth) und liest damit die Benutzerdaten (``…/userinfo``).

Das Token gilt fünf Minuten und wird nur für diesen einen Abruf gebraucht; danach hat Grafana eine
eigene Sitzung. Ohne Refresh-Token prüft Grafana den Ablauf nicht (oauthtoken/oauth_token.go,
v13.3.2). Codes und Tokens liegen nur im Speicher: Das Portal läuft in einem Prozess, und ein
Neustart bricht höchstens eine laufende Anmeldung ab.

Jede Person ist in Grafana Viewer: Quittiert wird im Portal.
"""

from __future__ import annotations

import base64
import binascii
import logging
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlencode

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from ..security import LoginThrottle, tokens_equal
from .config import MonitoringSettings
from .grafana import CLIENT_ID, CLIENT_SECRET_FILE, pkce_matches, read_secret, redirect_uri

logger = logging.getLogger(__name__)

CODE_SECONDS = 60
TOKEN_SECONDS = 300
MAX_PENDING = 1000
"""Obergrenze offener Codes und Tokens; schützt den Speicher vor endlosen Aufrufen."""
ROLE = "Viewer"
EMAIL_DOMAIN = "infraportal.invalid"
"""Grafana verlangt eine E-Mail-Adresse; ``.invalid`` ist dafür reserviert (RFC 2606)."""
NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache"}


@dataclass(frozen=True)
class Grant:
    user_id: int
    login: str
    name: str
    expires: float
    redirect_uri: str = ""
    challenge: str = ""


class LoginStore:
    """Codes und Zugriffstokens, nur im Speicher."""

    def __init__(self, clock=time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._codes: dict[str, Grant] = {}
        self._tokens: dict[str, Grant] = {}

    def _prune(self, items: dict[str, Grant]) -> None:
        now = self._clock()
        for key in [k for k, grant in items.items() if grant.expires <= now]:
            del items[key]
        while len(items) >= MAX_PENDING:
            del items[next(iter(items))]

    def issue_code(
        self, *, user_id: int, login: str, name: str, redirect: str, challenge: str
    ) -> str:
        code = secrets.token_urlsafe(32)
        with self._lock:
            self._prune(self._codes)
            self._codes[code] = Grant(
                user_id, login, name, self._clock() + CODE_SECONDS, redirect, challenge
            )
        return code

    def redeem_code(self, code: str) -> Grant | None:
        """Ein Code gilt einmal, auch wenn der Tausch danach scheitert."""
        with self._lock:
            grant = self._codes.pop(code, None)
        if grant is None or grant.expires <= self._clock():
            return None
        return grant

    def issue_token(self, grant: Grant) -> str:
        token = secrets.token_urlsafe(32)
        with self._lock:
            self._prune(self._tokens)
            self._tokens[token] = Grant(
                grant.user_id, grant.login, grant.name, self._clock() + TOKEN_SECONDS
            )
        return token

    def lookup_token(self, token: str) -> Grant | None:
        with self._lock:
            grant = self._tokens.get(token)
        if grant is None or grant.expires <= self._clock():
            return None
        return grant


STORE = LoginStore()
"""Ein Speicher je Prozess; Anwendung Monitoring und API teilen ihn."""


class LoginError(ValueError):
    """Ungültige Anfrage an ``authorize``: wird angezeigt, nie an Grafana zurückgeleitet."""


def authorize_redirect(
    settings: MonitoringSettings,
    params: dict[str, str],
    *,
    user_id: int,
    login: str,
    name: str,
    store: LoginStore = STORE,
) -> str:
    """Prüft die Anfrage von Grafana und liefert die Adresse für den Rücksprung mit Code."""
    if not settings.grafana:
        raise LoginError("Grafana ist auf diesem Server nicht eingerichtet.")
    if params.get("client_id") != CLIENT_ID:
        raise LoginError("Unbekannter Client.")
    expected = redirect_uri(settings)
    # Rücksprung nur an die eingetragene Adresse: Sonst ließe sich ein Code an Dritte lenken.
    if params.get("redirect_uri") != expected:
        raise LoginError("Unbekannte Rücksprungadresse.")
    if params.get("response_type") != "code":
        raise LoginError("Nur response_type=code.")
    challenge = params.get("code_challenge", "")
    if params.get("code_challenge_method") != "S256" or not 43 <= len(challenge) <= 128:
        raise LoginError("PKCE mit S256 fehlt.")
    state = params.get("state", "")
    if not state:
        raise LoginError("state fehlt.")
    code = store.issue_code(
        user_id=user_id, login=login, name=name, redirect=expected, challenge=challenge
    )
    return f"{expected}?{urlencode({'code': code, 'state': state})}"


def _client_ok(settings: MonitoringSettings, header: str) -> bool:
    secret = read_secret(settings, CLIENT_SECRET_FILE)
    scheme, _, value = header.partition(" ")
    if scheme.lower() != "basic" or not secret:
        return False
    try:
        decoded = base64.b64decode(value, validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError):
        return False
    client, _, presented = decoded.partition(":")
    return client == CLIENT_ID and tokens_equal(presented, secret)


def _error(code: str, status: int = 400) -> JSONResponse:
    headers = dict(NO_STORE)
    if status == 401:
        headers["WWW-Authenticate"] = 'Basic realm="grafana"'
    return JSONResponse({"error": code}, status_code=status, headers=headers)


def _peer(request: Request) -> str:
    return request.client.host if request.client else "unbekannt"


def create_router(
    settings: MonitoringSettings,
    store: LoginStore = STORE,
    *,
    throttle: LoginThrottle | None = None,
    client_ip: Callable[[Request], str] = _peer,
) -> APIRouter:
    """Token und Benutzerdaten für Grafana; ohne Token der API, eigene Anmeldung je Aufruf.

    ``throttle`` zählt falsche Client-Secrets je Adresse; die API gibt ihren
    eigenen mit, sodass Fehlversuche mit API-Token und Client-Secret zusammen zählen.
    """
    router = APIRouter()
    failures = throttle if throttle is not None else LoginThrottle(max_failures=10)

    @router.post("/token", include_in_schema=False)
    async def token(request: Request) -> JSONResponse:
        if not settings.grafana:
            raise HTTPException(status_code=404)
        ip = client_ip(request)
        # Versuch vor der Prüfung zählen (atomar), bei Erfolg zurücknehmen: wie bei der API.
        if not failures.try_acquire(ip):
            logger.warning("Grafana-Anmeldung: Token gedrosselt für %s", ip)
            return _error("invalid_client", 429)
        if not _client_ok(settings, request.headers.get("authorization", "")):
            logger.warning("Grafana-Anmeldung: Client-Anmeldung am Token abgelehnt von %s", ip)
            return _error("invalid_client", 401)
        failures.release(ip)
        async with request.form(max_files=0, max_fields=8) as form:
            fields = {k: v for k, v in form.items() if isinstance(v, str)}
        if fields.get("grant_type") != "authorization_code":
            return _error("unsupported_grant_type")
        grant = store.redeem_code(fields.get("code", ""))
        if (
            grant is None
            or fields.get("redirect_uri") != grant.redirect_uri
            or not pkce_matches(fields.get("code_verifier", ""), grant.challenge)
        ):
            return _error("invalid_grant")
        # Ohne expires_in und ohne refresh_token: Grafana prüft den Ablauf dann nicht.
        return JSONResponse(
            {"access_token": store.issue_token(grant), "token_type": "Bearer"},
            headers=NO_STORE,
        )

    @router.get("/userinfo", include_in_schema=False)
    def userinfo(request: Request) -> JSONResponse:
        if not settings.grafana:
            raise HTTPException(status_code=404)
        scheme, _, value = request.headers.get("authorization", "").partition(" ")
        grant = store.lookup_token(value) if scheme.lower() == "bearer" else None
        if grant is None:
            return JSONResponse(
                {"error": "invalid_token"},
                status_code=401,
                headers={**NO_STORE, "WWW-Authenticate": "Bearer"},
            )
        return JSONResponse(
            {
                # Fest je Konto des Portals; Grafana erkennt den Benutzer daran wieder.
                "sub": f"portal-{grant.user_id}",
                "login": grant.login,
                "name": grant.name,
                "email": f"user-{grant.user_id}@{EMAIL_DOMAIN}",
                "role": ROLE,
            },
            headers=NO_STORE,
        )

    return router
