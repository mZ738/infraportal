"""API für Skripte: zentral für alle Anwendungen unter /api/v1.

Angemeldet wird mit ``Authorization: Bearer <Token>`` statt mit einer Sitzung; die Tokens je
Client verwaltet ``apitokens.py`` (seit 4.0.0, bis 3.x zwei Einstellungen ``API_TOKEN`` und
``API_READ_TOKEN``). Jede Anwendung steuert einen Router bei; welche Endpunkte es gibt, zeigt
die Übersicht ``/api``
(aus derselben OpenAPI-Beschreibung, die ``/api/openapi.json`` liefert).

Dieses Modul kennt keine Anwendung (seit 3.71.0): Die Router und die Kennzahlen
der Übersicht stellt ``web/api_mounts.py`` zusammen und übergibt sie ``create_api`` als
``ApiMount``, ``OpenMount`` und ``OverviewSource``. Hier bleiben Token-Prüfung und Drosselung;
das Fehlerformat und das Lesen eines JSON-Bodys stehen in ``apiformat.py``.
"""

from __future__ import annotations

import codecs
import logging
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.responses import PlainTextResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from . import __version__
from .apiformat import (
    CODE_API_DISABLED,
    CODE_RATE_LIMITED,
    CODE_TOKEN_EXPIRED,
    CODE_TOKEN_INVALID,
    CODE_TOKEN_KIND,
    CODE_TOKEN_REVOKED,
    CODE_TOKEN_SCOPE,
    ApiError,
    install_error_format,
)
from .apitokens import (
    KIND_READ,
    SCOPE_PORTAL,
    STATE_EXPIRED,
    STATE_REVOKED,
    ApiTokenStore,
)
from .audit import API_CLIENT_KEY
from .config import MONITORING_APP, Settings
from .db import utc_now
from .security import LoginThrottle, tokens_equal
from .shared import keep
from .suggestions import SuggestionStore, UnknownFieldError
from .team_term import fill

logger = logging.getLogger(__name__)

API_PREFIX = "/api/v1"
MAX_IMPORT_BYTES = 1024 * 1024


class ImportResultModel(BaseModel):
    received: int = Field(description="Einträge in der Datei, ohne leere Zeilen")
    added: int = Field(description="Neu in die Liste aufgenommen")
    already_present: int = Field(description="Schon vorhanden oder in der Datei doppelt")


def decode_import(body: bytes) -> str:
    """UTF-8, mit oder ohne BOM, oder UTF-16 mit BOM (Out-File unter Windows PowerShell)."""
    encoding = (
        "utf-16" if body.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)) else "utf-8-sig"
    )
    try:
        return body.decode(encoding)
    except UnicodeError:
        raise HTTPException(status_code=400, detail="Die Datei ist nicht UTF-8") from None


class OverviewItem(BaseModel):
    """Kennzahlen des Portals in einem Objekt; null, wenn die Anwendung nicht läuft."""

    portal_version: str = Field(description="Version des Portals")
    generated_at: datetime = Field(description="Zeitpunkt der Antwort (UTC)")
    certificates: int | None = Field(description="Zertifikate ohne archivierte und ausgenommene")
    certificates_expired: int | None = Field(description="davon abgelaufen")
    certificates_critical: int | None = Field(description="davon Ablauf in höchstens 7 Tagen")
    certificates_warning: int | None = Field(description="davon Ablauf in höchstens 30 Tagen")
    certificates_ok: int | None = Field(description="davon später")
    monitor_targets: int | None = Field(description="Ziele der Überwachung; null, wenn sie aus ist")
    monitor_problems: int | None = Field(
        description="davon nicht erreichbar oder mit einem anderen oder unbekannten Zertifikat"
    )
    systems: int | None = Field(description="Server in Server / Systeme")
    systems_with_data: int | None = Field(description="davon mit Daten")
    systems_attention: int | None = Field(description="davon mit mindestens einem Kennzeichen")
    systems_patch_missing: int | None = Field(description="Patchday fehlt")
    systems_reboot_pending: int | None = Field(description="Neustart ausstehend")
    systems_disk_full: int | None = Field(description="Ein Laufwerk über der Schwelle")
    systems_disk_filling: int | None = Field(description="Ein Laufwerk in der Warnfrist voll")
    systems_inventory_failed: int | None = Field(description="Abfrage durch das Portal schlug fehl")
    systems_stale: int | None = Field(description="Letzte Meldung älter als die Frist")
    systems_service_stopped: int | None = Field(
        description="Ein Dienst mit Start „automatisch“ steht (seit 2.15.0)"
    )
    systems_support_end: int | None = Field(
        description="Support des Betriebssystems beendet oder endet bald (seit 2.15.0)"
    )
    systems_cert_expiring: int | None = Field(
        description="Ein Zertifikat auf dem Server läuft in höchstens 30 Tagen ab (seit 2.15.0)"
    )
    systems_task_failed: int | None = Field(
        description="Eine geplante Aufgabe endete mit Fehler (seit 2.15.0)"
    )
    systems_unexpected_restart: int | None = Field(
        description="Unerwarteter Neustart in 7 Tagen (seit 2.15.0)"
    )
    systems_defender: int | None = Field(
        description="Defender: Echtzeitschutz aus oder Signaturen zu alt (seit 2.15.0)"
    )
    software_products: int | None = Field(description="Produkte der Anwendung Software")
    software_updates: int | None = Field(description="Installationen mit älterer Version")
    firewall_servers: int | None = Field(description="Server im Firewall-Management")
    firewall_rules: int | None = Field(description="Firewall-Regeln")
    ad_orders_30d: int | None = Field(description="Aufträge der AD-Berechtigungen in 30 Tagen")


# Recht eines Endpunkts auf der Seite /api (seit 4.0.0): Es folgt der Prüfung, mit der die Route
# eingehängt ist, nicht der Methode. GET /systems/checks etwa gehört zum Heartbeat-Lauf und
# braucht Schreibrecht. Bis 3.x trennte die Seite stattdessen nach GET und dem Rest.
ACCESS_READ = "read"
ACCESS_WRITE = "write"
_ACCESS_OF_CHECK = {
    "require_token": ACCESS_WRITE,
    "require_read_token": ACCESS_READ,
    "require_scrape_token": ACCESS_READ,
}
_METHODS = ("get", "post", "put", "patch", "delete")


@dataclass(frozen=True)
class ApiMount:
    """Ein Router einer Anwendung, wie ``create_api`` ihn einhängt.

    Die Reihenfolge der Einhängepunkte ist die Reihenfolge auf der Seite ``/api``.
    """

    router: APIRouter
    prefix: str
    """Pfad unter ``/api/v1``, z. B. ``/systems``."""
    tag: str
    """Überschrift der Endpunkte in der Übersicht: der Name der Anwendung."""
    write: bool
    """Schreibend: braucht ein Token der Art „nur schreiben“ oder „lesen und schreiben“. Sonst
    eines der Art „nur lesen“ oder „lesen und schreiben“."""

    @property
    def scope(self) -> str:
        """Geltungsbereich für die Tokens: der erste Abschnitt des Pfads, z. B. ``systems``."""
        return self.prefix.strip("/").split("/", 1)[0]


@dataclass(frozen=True)
class OpenMount:
    """Ein Router mit eigener Anmeldung je Aufruf, ohne das Token der API.

    ``build`` bekommt die Drosselung der API, damit Fehlversuche dort und hier zusammen zählen.
    Eingehängt wird er nach allen anderen, ohne Tag.
    """

    prefix: str
    build: Callable[[LoginThrottle], APIRouter]


OverviewSource = Callable[[datetime], dict[str, Any]]
"""Kennzahlen einer Anwendung für ``/overview``: Felder von ``OverviewItem`` mit ihrem Wert zum
übergebenen Zeitpunkt. Eine Anwendung, die nicht läuft, hat keinen Lieferanten; ihre Felder
bleiben null."""


def create_api(
    settings: Settings,
    *,
    client_ip: Callable[[Request], str],
    suggestion_store: SuggestionStore,
    tokens: ApiTokenStore,
    mounts: Sequence[ApiMount] = (),
    overview_sources: Sequence[OverviewSource] = (),
    monitoring_metrics: Callable[[], str] | None = None,
    scrape_token: Callable[[], str] | None = None,
    open_mounts: Sequence[OpenMount] = (),
) -> FastAPI:
    api = FastAPI(
        title=f"{settings.title}: API",
        version=__version__,
        description=(
            "Aufrufe per Skript. Anmeldung mit einem API-Token je Client (Seite API, Reiter "
            "Tokens). Fehler kommen als application/problem+json (RFC 9457)."
        ),
        servers=[{"url": API_PREFIX}],
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    throttle = keep(
        settings.database_path,
        "throttle.api",
        lambda: LoginThrottle(max_failures=10, window_seconds=900),
    )
    bearer = HTTPBearer(auto_error=False, description="API-Token des Clients")
    # Seit 4.0.0: jeder Fehler als application/problem+json, auch die belegte
    # Datenbank (503 mit Retry-After, seit 3.71.0) und ein unbekannter Pfad.
    install_error_format(api)

    def check_token(
        request: Request,
        credentials: HTTPAuthorizationCredentials | None,
        *,
        write: bool,
        scope: str,
    ) -> None:
        """Prüft das Token des Aufrufs: vorhanden, gültig, für ``scope`` und für die Richtung.

        Der Wert eines Tokens steht nie im Protokoll, nur der Name des Clients.
        """
        if not tokens.exists():
            raise ApiError(404, "Die API ist aus (kein API-Token angelegt)", code=CODE_API_DISABLED)
        ip = client_ip(request)
        if not throttle.try_acquire(ip):
            raise ApiError(429, "Zu viele Fehlversuche", code=CODE_RATE_LIMITED)
        token = tokens.match(credentials.credentials if credentials else None)
        if token is None:
            logger.warning("API-Aufruf abgelehnt: falsches oder fehlendes Token von %s", ip)
            raise ApiError(
                401,
                "Token fehlt oder ist falsch",
                code=CODE_TOKEN_INVALID,
                headers={"WWW-Authenticate": "Bearer"},
            )
        # Der Wert stimmt: kein Rateversuch, auch wenn das Token gesperrt oder abgelaufen ist.
        throttle.release(ip)
        now = utc_now()
        path = request.url.path
        state = token.state(now)
        if state in (STATE_REVOKED, STATE_EXPIRED):
            revoked = state == STATE_REVOKED
            logger.warning(
                "API-Aufruf abgelehnt: Token von %r ist %s (%s von %s)",
                token.client,
                "gesperrt" if revoked else "abgelaufen",
                path,
                ip,
            )
            raise ApiError(
                401,
                "Dieses Token ist gesperrt" if revoked else "Dieses Token ist abgelaufen",
                code=CODE_TOKEN_REVOKED if revoked else CODE_TOKEN_EXPIRED,
                headers={"WWW-Authenticate": "Bearer"},
            )
        if not token.covers(scope):
            logger.warning(
                "API-Aufruf abgelehnt: Token von %r gilt nicht für %s (%s)", token.client, path, ip
            )
            raise ApiError(
                403, "Dieses Token gilt nicht für diese Anwendung", code=CODE_TOKEN_SCOPE
            )
        if not token.may(write=write):
            logger.warning(
                "API-Aufruf abgelehnt: Token von %r (%s) für %s von %s",
                token.client,
                token.kind_title,
                path,
                ip,
            )
            raise ApiError(
                403,
                "Dieses Token darf nur lesen"
                if token.kind == KIND_READ
                else "Dieses Token darf nur schreiben",
                code=CODE_TOKEN_KIND,
            )
        tokens.touch(token, now)
        request.scope.setdefault("state", {})[API_CLIENT_KEY] = token.client
        logger.info("API-Aufruf %s %s von %s (Client %r)", request.method, path, ip, token.client)

    def requirement(scope: str, *, write: bool) -> Callable[..., None]:
        """Die Prüfung für einen Einhängepunkt. Der Name der Funktion nennt die Richtung
        (``require_token`` schreibend, ``require_read_token`` lesend), ``scope`` den Bereich;
        ``tests/kern/test_api_aufbau.py`` liest beides."""

        def check(
            request: Request,
            credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
        ) -> None:
            check_token(request, credentials, write=write, scope=scope)

        check.__name__ = "require_token" if write else "require_read_token"
        check.scope = scope  # type: ignore[attr-defined]
        return check

    require_token = requirement(SCOPE_PORTAL, write=True)
    require_read_token = requirement(SCOPE_PORTAL, write=False)

    @api.post(
        "/suggestions/{name}",
        response_model=ImportResultModel,
        tags=["Vorschlagslisten"],
        summary="Vorschlagsliste aus einer Textdatei ergänzen",
        description=(
            "Der Text enthält je Zeile einen Eintrag (Content-Type text/plain). Vorhandene "
            "Einträge werden nicht verdoppelt, Groß- und Kleinschreibung zählt nicht. Es wird nur "
            "ergänzt, nichts entfernt. Bei einer ungültigen Zeile ändert sich nichts. "
            "Liste system: Server, die so kommen, fragt das Portal automatisch ab "
            "(seit 2.13.0). "
            f"Listen: {', '.join(sorted(suggestion_store.fields))}."
        ),
        dependencies=[Depends(require_token)],
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {"text/plain": {"schema": {"type": "string"}}},
            }
        },
        responses={
            400: {"description": "Ungültige Zeile (mit Nummer) oder keine Einträge"},
            401: {"description": "Token fehlt oder ist falsch"},
            404: {"description": "Liste unbekannt oder API aus (kein API-Token angelegt)"},
            413: {"description": "Datei größer als 1 MB"},
            429: {"description": "Zu viele Fehlversuche von dieser Adresse"},
        },
    )
    async def import_suggestions(name: str, request: Request) -> ImportResultModel:
        length = request.headers.get("content-length", "")
        if length.isascii() and length.isdigit() and int(length[:18]) > MAX_IMPORT_BYTES:
            raise HTTPException(status_code=413, detail="Datei größer als 1 MB")
        body = bytearray()
        async for chunk in request.stream():
            body += chunk
            if len(body) > MAX_IMPORT_BYTES:
                raise HTTPException(status_code=413, detail="Datei größer als 1 MB")
        text = decode_import(bytes(body))
        try:
            result = await run_in_threadpool(suggestion_store.import_lines, name, text)
        except UnknownFieldError:
            raise HTTPException(status_code=404, detail="Liste unbekannt") from None
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        logger.info(
            "Vorschlagsliste %s per API ergänzt: %d neu, %d vorhanden",
            name,
            result.added,
            result.already_present,
        )
        return ImportResultModel(
            received=result.received, added=result.added, already_present=result.already_present
        )

    @api.get(
        "/overview",
        response_model=OverviewItem,
        tags=["Übersicht"],
        summary="Kennzahlen des Portals in einem Objekt, z. B. für ein Dashboard",
        description=(
            "Zählt Zertifikate nach Restlaufzeit, Ziele der Überwachung, Server nach Kennzeichen "
            "(wie die Liste im Portal), Software-Updates, Firewall-Regeln und Aufträge. Felder "
            "einer Anwendung, die nicht läuft, sind null. Braucht ein Token mit Leserecht für "
            "„Portal“ (seit 2.14.0)."
        ),
        dependencies=[Depends(require_read_token)],
        responses={
            401: {"description": "Token fehlt oder ist falsch"},
            404: {"description": "API aus (kein API-Token angelegt)"},
            429: {"description": "Zu viele Fehlversuche von dieser Adresse"},
        },
    )
    def overview() -> OverviewItem:
        now = utc_now()
        values: dict[str, Any] = dict.fromkeys(OverviewItem.model_fields)
        for source in overview_sources:
            values.update(source(now))
        values.update(portal_version=__version__, generated_at=now)
        return OverviewItem(**values)

    for mount in mounts:
        api.include_router(
            mount.router,
            prefix=mount.prefix,
            tags=[mount.tag],
            dependencies=[Depends(requirement(mount.scope, write=mount.write))],
        )
    if monitoring_metrics is not None:

        def require_scrape_token(
            request: Request,
            credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
        ) -> None:
            """Token aus der Datei des Bündels; sonst wie jeder lesende Aufruf."""
            presented = credentials.credentials if credentials else None
            own = scrape_token() if scrape_token is not None else ""
            if own and tokens_equal(presented, own):
                return
            check_token(request, credentials, write=False, scope=MONITORING_APP)

        @api.get(
            f"/{MONITORING_APP}/metrics",
            response_class=PlainTextResponse,
            tags=["Monitoring"],
            summary="Messwerte für Prometheus",
            description=(
                "Textformat von Prometheus: Prüfungen je Server, freier Platz und Prognose je "
                "Laufwerk, Patch-Stand, fällige Zertifikate und Zertifikatswechsel überwachter "
                "Adressen. Das mitgelieferte Prometheus fragt mit einem eigenen Token ab (Datei "
                "secrets/scrape-token im Ordner des Bündels); ein API-Token mit Leserecht für "
                "Monitoring genügt ebenso (seit 3.0.0)."
            ),
            dependencies=[Depends(require_scrape_token)],
            responses={
                200: {"content": {"text/plain": {}}, "description": "Messwerte"},
                401: {"description": "Token fehlt oder ist falsch"},
            },
        )
        async def metrics() -> PlainTextResponse:
            text = await run_in_threadpool(monitoring_metrics)
            return PlainTextResponse(text, media_type="text/plain; version=0.0.4; charset=utf-8")

    for mount in open_mounts:
        api.include_router(mount.build(throttle), prefix=mount.prefix)

    plain = api.openapi

    def openapi() -> dict[str, Any]:
        """Die Beschreibung mit dem eingestellten Wort für ein Team (team_term.py)."""
        return _filled(plain())

    api.openapi = openapi
    return api


def _filled(node: Any) -> Any:
    if isinstance(node, dict):
        return {key: _filled(value) for key, value in node.items()}
    if isinstance(node, list):
        return [_filled(value) for value in node]
    return fill(node) if isinstance(node, str) else node


def endpoint_scope(path: str) -> str:
    """Geltungsbereich eines Pfads unter ``/api/v1``, wie die Tokens ihn prüfen: der erste
    Abschnitt, für ``/overview`` und ``/suggestions`` „Portal“."""
    first = path.strip("/").split("/", 1)[0]
    return SCOPE_PORTAL if first in ("overview", "suggestions") else first


def _route_checks(
    router: object, prefix: str = "", checks: tuple[Callable[..., Any], ...] = ()
) -> Iterator[tuple[tuple[str, str], tuple[str, str]]]:
    """((Methode, Pfad), (Recht, Bereich)) je Route, aus den Prüfungen, mit denen sie eingehängt
    ist. Eingebundene Router stehen verschachtelt (``original_router``) und tragen ihre Prüfungen
    im ``include_context``."""
    for route in getattr(router, "routes", ()):
        if hasattr(route, "original_router"):
            context = route.include_context
            yield from _route_checks(
                route.original_router,
                prefix + (context.prefix or ""),
                checks + tuple(d.dependency for d in context.dependencies),
            )
            continue
        own = checks + tuple(d.dependency for d in getattr(route, "dependencies", ()))
        found = [c for c in own if getattr(c, "__name__", "") in _ACCESS_OF_CHECK]
        if not found:
            continue
        check = found[-1]
        access = _ACCESS_OF_CHECK[check.__name__]
        scope = getattr(check, "scope", "")
        for method in getattr(route, "methods", ()) or ():
            yield (method, prefix + route.path), (access, scope)


def describe_endpoints(api: FastAPI) -> list[dict[str, object]]:
    """Die Endpunkte aus der OpenAPI-Beschreibung, aufbereitet für die Übersichtsseite."""
    schema = api.openapi()
    checks = dict(_route_checks(api))
    endpoints: list[dict[str, object]] = []
    for path, operations in schema.get("paths", {}).items():
        for method in _METHODS:
            operation = operations.get(method)
            if operation is None:
                continue
            parameters = [
                {
                    "name": parameter["name"],
                    "location": {"query": "Abfrage", "path": "Pfad"}.get(
                        parameter["in"], parameter["in"]
                    ),
                    "required": parameter.get("required", False),
                    "type": parameter.get("schema", {}).get("type", ""),
                    "default": parameter.get("schema", {}).get("default"),
                    "description": parameter.get("description", ""),
                }
                for parameter in operation.get("parameters", [])
            ]
            responses = [
                {"status": status, "description": response.get("description", "")}
                for status, response in sorted(operation.get("responses", {}).items())
                if status != "422"
            ]
            access, scope = checks.get((method.upper(), path), (ACCESS_READ, ""))
            endpoints.append(
                {
                    "method": method.upper(),
                    "access": access,
                    "scope": scope or endpoint_scope(path),
                    "path": API_PREFIX + path,
                    "tag": (operation.get("tags") or [""])[0],
                    "summary": operation.get("summary", ""),
                    "description": operation.get("description", ""),
                    "parameters": parameters,
                    "responses": responses,
                }
            )
    return endpoints
