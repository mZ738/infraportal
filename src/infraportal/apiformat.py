"""Form der API für Skripte (seit 4.0.0): ein Fehlerformat und das Lesen eines JSON-Bodys.

**Fehlerformat.** Jeder Fehler unter ``/api/v1`` ist ein Objekt nach
RFC 9457 („Problem Details for HTTP APIs“), ``Content-Type: application/problem+json``::

    {"type": "about:blank", "title": "Unauthorized", "status": 401,
     "code": "token_expired", "detail": "Dieses Token ist abgelaufen"}

``detail`` ist immer ein Text für Menschen, ``code`` eine feste Kennung für Skripte. Bei einer
ungültigen Anfrage (422 aus der Prüfung der Parameter) nennt ``errors`` zusätzlich jedes Feld.
Bis 3.x war ``detail`` dort eine Liste, ein unbekannter Pfad kam ohne Kennung und ein Fehler des
Portals als Text.

**JSON-Body.** ``read_json_body`` liest einen Body höchstens bis zur genannten
Grenze. Bis 3.x las jeder Endpunkt einen Body ohne ``Content-Length`` erst ganz und prüfte dann.

Dieses Modul kennt keine Anwendung.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Mapping
from http import HTTPStatus
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from .ui.kit import BUSY_MESSAGE, RETRY_AFTER_SECONDS, database_busy

logger = logging.getLogger(__name__)

PROBLEM_MEDIA_TYPE = "application/problem+json"

CODE_API_DISABLED = "api_disabled"
CODE_TOKEN_INVALID = "token_invalid"  # noqa: S105 - Kennung eines Fehlers, kein Wert
CODE_TOKEN_EXPIRED = "token_expired"  # noqa: S105
CODE_TOKEN_REVOKED = "token_revoked"  # noqa: S105
CODE_TOKEN_KIND = "token_kind"  # noqa: S105
CODE_TOKEN_SCOPE = "token_scope"  # noqa: S105
CODE_RATE_LIMITED = "rate_limited"
CODE_DATABASE_BUSY = "database_busy"
CODE_VALIDATION = "validation_error"
CODE_TOO_LARGE = "too_large"
CODE_INTERNAL = "internal_error"
CODE_UPSTREAM_FAILED = "upstream_failed"

_CODES = {
    400: "bad_request",
    401: CODE_TOKEN_INVALID,
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    413: CODE_TOO_LARGE,
    422: CODE_VALIDATION,
    429: CODE_RATE_LIMITED,
    500: CODE_INTERNAL,
    502: CODE_UPSTREAM_FAILED,
    503: "unavailable",
}
"""Kennung je Status, wenn der Endpunkt keine eigene nennt."""

CODE_TEXTS = {
    CODE_API_DISABLED: "Die API ist aus: Es gibt kein API-Token.",
    CODE_TOKEN_INVALID: "Token fehlt oder ist falsch.",
    CODE_TOKEN_EXPIRED: "Das Token ist abgelaufen.",
    CODE_TOKEN_REVOKED: "Das Token ist gesperrt.",
    CODE_TOKEN_KIND: "Die Art des Tokens erlaubt den Aufruf nicht (nur lesen oder nur schreiben).",
    CODE_TOKEN_SCOPE: "Das Token gilt nicht für diese Anwendung.",
    CODE_RATE_LIMITED: "Zu viele Fehlversuche von dieser Adresse.",
    CODE_DATABASE_BUSY: "Die Datenbank ist gerade belegt; nach Retry-After Sekunden wiederholen.",
    CODE_VALIDATION: "Die Anfrage ist ungültig; detail nennt den Grund, errors die Felder.",
    CODE_TOO_LARGE: "Die Anfrage ist größer als die Grenze des Endpunkts.",
    "bad_request": "Die Anfrage lässt sich nicht verarbeiten; detail nennt den Grund.",
    "forbidden": "Der Aufruf ist nicht erlaubt.",
    "not_found": "Pfad, Eintrag oder Funktion gibt es nicht.",
    "method_not_allowed": "Der Pfad kennt diese Methode nicht.",
    "conflict": "Der Zustand des Eintrags lässt den Aufruf nicht zu.",
    CODE_UPSTREAM_FAILED: "Ein angebundenes System hat den Aufruf abgelehnt oder ist nicht"
    " erreichbar; bei den Zertifikats-Tickets steht das Ergebnis des Laufs daneben.",
    CODE_INTERNAL: "Fehler im Portal; Einzelheiten stehen nur in seinem Protokoll.",
}
"""Alle Kennungen mit ihrer Bedeutung, für die Seite „API“ und die Doku."""


class ApiError(HTTPException):
    """Ein Fehler der API mit eigener Kennung (``code``)."""

    def __init__(
        self,
        status_code: int,
        detail: str,
        *,
        code: str = "",
        headers: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(status_code=status_code, detail=detail, headers=dict(headers or {}))
        self.code = code


def _title(status: int) -> str:
    try:
        return HTTPStatus(status).phrase
    except ValueError:
        return "Error"


def problem(
    status: int,
    detail: str,
    *,
    code: str = "",
    errors: list[dict[str, str]] | None = None,
    headers: Mapping[str, str] | None = None,
    extra: Mapping[str, Any] | None = None,
) -> JSONResponse:
    """Die Antwort eines Fehlers im einheitlichen Format.

    ``extra`` sind Erweiterungsfelder nach RFC 9457, Abschnitt 3.2, etwa das Ergebnis eines
    Laufs, der zum Teil gescheitert ist. Die fünf festen Felder überschreiben sie nicht.
    """
    body: dict[str, Any] = {
        **(extra or {}),
        "type": "about:blank",
        "title": _title(status),
        "status": status,
        "code": code or _CODES.get(status, f"http_{status}"),
        "detail": detail,
    }
    if errors:
        body["errors"] = errors
    return JSONResponse(
        body, status_code=status, headers=dict(headers or {}), media_type=PROBLEM_MEDIA_TYPE
    )


def install_error_format(api: FastAPI) -> None:
    """Hängt die Behandlung aller Fehler an ``api``: jede Antwort im selben Format."""

    @api.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        # Ein detail, das kein Text ist, bliebe eine zweite Form: dann gilt der Text des Status.
        detail = (
            exc.detail if isinstance(exc.detail, str) and exc.detail else _title(exc.status_code)
        )
        return problem(
            exc.status_code,
            detail,
            code=getattr(exc, "code", ""),
            headers=exc.headers,
        )

    @api.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError) -> JSONResponse:
        errors = [
            {
                "field": ".".join(str(part) for part in error.get("loc", ())),
                "message": str(error.get("msg", "")),
            }
            for error in exc.errors()
        ]
        fields = ", ".join(dict.fromkeys(error["field"] for error in errors if error["field"]))
        detail = "Die Anfrage ist ungültig" + (f": {fields}" if fields else "")
        return problem(422, detail, errors=errors)

    @api.exception_handler(sqlite3.OperationalError)
    async def database_error(request: Request, exc: sqlite3.OperationalError) -> JSONResponse:
        """Belegte Datenbank = 503 mit ``Retry-After`` (seit 3.71.0)."""
        if not database_busy(exc):
            raise exc
        return problem(
            503,
            BUSY_MESSAGE,
            code=CODE_DATABASE_BUSY,
            headers={"Retry-After": str(RETRY_AFTER_SECONDS)},
        )

    @api.exception_handler(Exception)
    async def internal_error(request: Request, exc: Exception) -> JSONResponse:
        """Fehler des Portals: dieselbe Form, ohne Typ und Meldung der Ausnahme. Starlette reicht
        die Ausnahme danach weiter, sie steht mit Ablauf im Protokoll des Servers."""
        return problem(500, "Fehler im Portal")


async def read_json_body(
    request: Request, max_bytes: int, *, too_large: str = "Meldung zu groß"
) -> Any:
    """Der Body als JSON, höchstens ``max_bytes`` groß.

    Nennt die Anfrage eine größere Länge, wird nichts gelesen. Ohne ``Content-Length``
    (``Transfer-Encoding: chunked``) endet das Lesen mit dem ersten Stück über der Grenze. 413 bei
    zu großem Body, 422 bei ungültigem JSON. ``utf-8-sig``, weil Windows PowerShell 5.1 JSON mit
    BOM schreibt. Geparst wird im Threadpool, nicht im Event-Loop.
    """
    length = request.headers.get("content-length", "")
    if length.isascii() and length.isdigit() and (len(length) > 18 or int(length) > max_bytes):
        raise ApiError(413, too_large)
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > max_bytes:
            raise ApiError(413, too_large)
    try:
        return await run_in_threadpool(json.loads, bytes(body).decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ApiError(422, "Kein gültiges JSON in UTF-8") from None
