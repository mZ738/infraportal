"""Seite „API“, Reiter „Tokens“ (seit 4.0.0): API-Tokens je Client anlegen, anzeigen, sperren,
löschen. Nur für Admins; Daten und Regeln: ``apitokens.py``.

Die Liste steht auf der Seite ``/api`` (``api_pages.py``), die schreibenden Routen liegen wie
alle der Verwaltung unter ``/admin/``. Jede Aktion steht mit dem Namen des Clients im
Änderungsprotokoll, auch das Anzeigen; der Wert eines Tokens steht dort nie.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from ..api import ApiMount
from ..apitokens import (
    DEFAULT_EXPIRY_DAYS,
    KIND_TITLES,
    LEGACY_EXPIRY_DAYS,
    MAX_CLIENT_LENGTH,
    SCOPE_PORTAL,
    SCOPE_PORTAL_TITLE,
    STATE_EXPIRED,
    STATE_EXPIRING,
    STATE_REVOKED,
    WARN_DAYS,
    ApiToken,
    ApiTokenStore,
    TokenError,
    check_client,
    check_expiry,
    check_kind,
)
from ..audit import note as audit_note
from ..dates import format_day
from ..db import utc_now
from ..fielderrors import FormError
from ..repository import Session
from ..secretstore import SecretError
from ..ui.kit import recorded
from .context import PortalContext

PATH = "/admin/api-tokens"
PAGE = "/api?tab=tokens"
TAB_TOKENS = "tokens"
_APP_FIELD = "app-"
_MAX_FIELDS = 40
_FIELD_ORDER = ("client", "kind", "apps", "expires_days")


def scope_titles(mounts: Sequence[ApiMount]) -> dict[str, str]:
    """Wofür ein Token gelten kann: „Portal“ und jede Anwendung mit Endpunkten, in der
    Reihenfolge der Seite ``/api``."""
    titles = {SCOPE_PORTAL: SCOPE_PORTAL_TITLE}
    for mount in mounts:
        titles.setdefault(mount.scope, mount.tag)
    return titles


@dataclass(frozen=True)
class TokenRow:
    token: ApiToken
    state: str
    days_left: int | None
    apps: tuple[str, ...]
    """Titel der Anwendungen; eine nicht mehr eingeschaltete erscheint mit ihrer Kennung."""


@dataclass(frozen=True)
class TokenView:
    rows: tuple[TokenRow, ...]
    inherited: int
    """Übernommene Tokens, die noch gelten."""
    expiring: int
    """Tokens, die in den nächsten 14 Tagen ablaufen."""
    expired: int


def token_view(store: ApiTokenStore, titles: dict[str, str], now: datetime) -> TokenView:
    rows = []
    for token in store.all():
        apps = (
            ("alle Anwendungen",)
            if token.all_apps
            else tuple(titles.get(app, app) for app in sorted(token.apps, key=_order(titles)))
        )
        rows.append(TokenRow(token, token.state(now), token.days_left(now), apps))
    return TokenView(
        rows=tuple(rows),
        inherited=sum(1 for row in rows if row.token.inherited and row.token.usable(now)),
        expiring=sum(1 for row in rows if row.state == STATE_EXPIRING),
        expired=sum(1 for row in rows if row.state == STATE_EXPIRED),
    )


def _order(titles: dict[str, str]) -> Callable[[str], tuple[int, str]]:
    position = {scope: index for index, scope in enumerate(titles)}
    return lambda app: (position.get(app, len(position)), app)


class TokenPage(Protocol):
    """Die Seite ``/api`` mit dem Reiter „Tokens“, wie ``api_pages`` sie rendert."""

    def __call__(self, request: Request, session: Session, **extra: Any) -> Response: ...


def template_values() -> dict[str, object]:
    """Feste Werte für die Vorlage."""
    return {
        "token_kinds": KIND_TITLES,
        "token_default_days": DEFAULT_EXPIRY_DAYS,
        "token_warn_days": WARN_DAYS,
        "token_legacy_days": LEGACY_EXPIRY_DAYS,
        "token_max_client": MAX_CLIENT_LENGTH,
        "token_states": {
            "expiring": STATE_EXPIRING,
            "expired": STATE_EXPIRED,
            "off": STATE_REVOKED,
        },
    }


def create_router(
    ctx: PortalContext,
    store: ApiTokenStore,
    titles: dict[str, str],
    page: TokenPage,
    *,
    changed: Callable[[], None] | None = None,
) -> APIRouter:
    """``changed`` läuft nach Anlegen, Sperren und Löschen: Das Monitoring schreibt dann die
    Anmeldung an Prometheus neu (Benutzer ``token``)."""
    router = APIRouter()
    admin_session = ctx.admin_session
    read_form = ctx.read_form
    redirect = ctx.redirect
    login_redirect = ctx.login_redirect

    def note(request: Request, session: Session, action: str, target: str) -> None:
        audit_note(request, ctx.audit, session.user.username, action, target=target)

    def target_of(
        client: str, kind: str, apps: Sequence[str], all_apps: bool, expires_at: datetime | None
    ) -> str:
        """Ziel im Änderungsprotokoll: Client, Art, Anwendungen, Ablauf. Nie der Wert."""
        where = "alle Anwendungen" if all_apps else ", ".join(sorted(apps))
        expiry = f"Ablauf {format_day(expires_at.date())}" if expires_at else "kein Ablauf"
        return f"{client} ({KIND_TITLES.get(kind, kind)}; {where}; {expiry})"

    def describe(token: ApiToken) -> str:
        return target_of(
            token.client, token.kind, sorted(token.apps), token.all_apps, token.expires_at
        )

    def no_store(response: Response) -> Response:
        # Die Seite enthält ein Token im Klartext: nicht im Cache des Browsers oder eines Proxys.
        response.headers["Cache-Control"] = "no-store"
        return response

    def notify_changed() -> None:
        if changed is not None:
            changed()

    async def admin(request: Request) -> Session | None:
        return await run_in_threadpool(admin_session, request)

    @router.post(PATH, response_class=HTMLResponse)
    async def create(request: Request) -> Response:
        session = await admin(request)
        if session is None:
            return login_redirect(PAGE)
        form = await read_form(request, session.csrf_token, max_fields=_MAX_FIELDS)
        chosen = sorted(
            name[len(_APP_FIELD) :]
            for name, value in form.items()
            if name.startswith(_APP_FIELD) and value == "1"
        )

        def handle() -> Response:
            errors: dict[str, str] = {}
            client = kind = ""
            expires_at = None
            for field, check in (
                ("client", lambda: check_client(form.get("client", ""))),
                ("kind", lambda: check_kind(form.get("kind", ""))),
                ("expires_days", lambda: check_expiry(form.get("expires_days", ""), utc_now())),
            ):
                try:
                    value = check()
                except TokenError as exc:
                    errors[exc.field] = str(exc)
                    continue
                if field == "client":
                    client = str(value)
                elif field == "kind":
                    kind = str(value)
                else:
                    expires_at = value if isinstance(value, datetime) else None
            if not chosen:
                errors["apps"] = "Bitte mindestens eine Anwendung wählen."
            elif any(app not in titles for app in chosen):
                errors["apps"] = "Eine gewählte Anwendung gibt es nicht."
            # Die Hinweise oben in der Reihenfolge der Felder des Formulars.
            errors = {key: errors[key] for key in _FIELD_ORDER if key in errors}
            created: tuple[ApiToken, str] | None = None
            if not errors:
                try:
                    # Das Ziel steht vorher fest: Der Eintrag entsteht in der Transaktion, die
                    # das Token anlegt.
                    target = target_of(client, kind, chosen, False, expires_at)
                    with recorded(note, request, session, "API-Token anlegen", target):
                        created = store.create(
                            client, kind, chosen, expires_at, session.user.username
                        )
                except TokenError as exc:
                    errors[exc.field] = str(exc)
                except SecretError:
                    errors["client"] = (
                        "Das Token ließ sich nicht verschlüsseln: Schlüsseldatei prüfen."
                    )
            if created is None:
                return page(
                    request,
                    session,
                    error=FormError(errors),
                    token_form={**form, "apps": chosen},
                    status_code=400,
                )
            notify_changed()
            token, value = created
            return no_store(page(request, session, revealed=(token, value, True)))

        return await run_in_threadpool(handle)

    def _token(token_id: int) -> ApiToken:
        token = store.get(token_id)
        if token is None:
            raise StarletteHTTPException(status_code=404)
        return token

    @router.post(PATH + "/{token_id}/show", response_class=HTMLResponse)
    async def show(request: Request, token_id: int) -> Response:
        session = await admin(request)
        if session is None:
            return login_redirect(PAGE)
        await read_form(request, session.csrf_token)

        def handle() -> Response:
            token = _token(token_id)
            try:
                value = store.reveal(token.id)
            except SecretError:
                return redirect(f"{PAGE}&msg=token_unreadable")
            if value is None:
                raise StarletteHTTPException(status_code=404)
            # Erst protokollieren, dann zeigen: Scheitert der Eintrag, bleibt das Token verborgen.
            with recorded(note, request, session, "API-Token anzeigen", token.client):
                pass
            return no_store(page(request, session, revealed=(token, value, False)))

        return await run_in_threadpool(handle)

    @router.post(PATH + "/{token_id}/revoke", response_class=HTMLResponse)
    async def revoke(request: Request, token_id: int) -> Response:
        session = await admin(request)
        if session is None:
            return login_redirect(PAGE)
        form = await read_form(request, session.csrf_token)

        def handle() -> Response:
            token = _token(token_id)
            if form.get("confirm") != "1":
                return redirect(f"{PAGE}&msg=token_confirm")
            if token.revoked_at is None:
                with recorded(note, request, session, "API-Token sperren", describe(token)):
                    store.revoke(token.id, session.user.username)
                notify_changed()
            return redirect(f"{PAGE}&msg=token_revoked")

        return await run_in_threadpool(handle)

    @router.post(PATH + "/{token_id}/delete", response_class=HTMLResponse)
    async def delete(request: Request, token_id: int) -> Response:
        session = await admin(request)
        if session is None:
            return login_redirect(PAGE)
        form = await read_form(request, session.csrf_token)

        def handle() -> Response:
            token = _token(token_id)
            if form.get("confirm") != "1":
                return redirect(f"{PAGE}&msg=token_confirm")
            with recorded(note, request, session, "API-Token löschen", describe(token)):
                store.delete(token.id)
            notify_changed()
            return redirect(f"{PAGE}&msg=token_deleted")

        return await run_in_threadpool(handle)

    return router
