"""Konto: eigenes Zugriffstoken für Azure DevOps (seit 4.2.0, devopsaccounts.py) und das
eigene Konto dort für „Zugewiesen an“ (seit 4.6.0).

Das Konto trägt niemand mehr von Hand ein: Das Portal liest es mit dem Zugriffstoken der Person.
Ein Token wird nur gespeichert, wenn Azure DevOps dazu ein Konto mit Domäne nennt
(``DOMÄNE\\konto`` oder E-Mail-Adresse); das gelesene Konto ersetzt dann jedes frühere.
"""

from __future__ import annotations

import re
from datetime import date

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from ..dates import parse_day
from ..devopsaccounts import DevopsAccounts, check_pat
from ..integrations.azuredevops.client import (
    AzureDevOpsError,
    WorkItemClient,
    is_qualified,
)
from ..repository import User
from ..secretstore import SecretError
from ..security import LoginThrottle
from .common import _client_ip, logger
from .context import PortalContext

_STATUS = re.compile(r"HTTP ([0-9]{3})(?![0-9])")


def _brief(exc: Exception) -> str:
    """Fürs Protokoll: Art des Fehlers und HTTP-Status, nie der Text, den Azure DevOps schickt."""
    found = _STATUS.search(str(exc))
    return f"{type(exc).__name__}, HTTP {found.group(1) if found else '-'}"


def _account_of(client: object) -> str:
    """Konto, dem das Token des Clients gehört; leer, wenn er es nicht nennt."""
    reader = getattr(client, "current_account", None)
    if reader is None:
        return ""
    try:
        return str(reader())
    except AzureDevOpsError as exc:
        logger.warning("Konto in Azure DevOps nicht gelesen (%s)", _brief(exc))
        return ""


def _checked_account(shared: WorkItemClient, pat: str) -> tuple[str, str]:
    """(Konto, Meldung): das Konto, das Azure DevOps zu einem neuen Token nennt, oder leer mit
    dem Schlüssel der Meldung, warum das Token nicht gespeichert wird. Ändert nichts.

    Drei Gründe: Azure DevOps nimmt das Token nicht an (gelesen wird eine Liste, Recht
    „Arbeitselemente: Lesen“), nennt kein Konto dazu oder nennt es ohne Domäne."""
    renewed = getattr(shared, "with_pat", None)
    if renewed is None:
        return "", "devops_account_unread"
    own = renewed(pat)
    try:
        own.field_names()
    except AzureDevOpsError as exc:
        logger.warning("Azure-DevOps-Token nicht angenommen (%s)", _brief(exc))
        return "", "devops_rejected"
    name = " ".join(_account_of(own).split())
    if not name:
        return "", "devops_account_unread"
    if not is_qualified(name):
        return "", "devops_account_plain"
    return name, ""


def token_throttle() -> LoginThrottle:
    """Seit 4.10.0: höchstens fünf Prüfungen eines Tokens gegen Azure DevOps in 15 Minuten je
    Person; eine gespeicherte zählt nicht. „Konto“ und der Einrichtungs-Dialog teilen sich
    eine Drossel (``setup_wizard.install``)."""
    return LoginThrottle(max_failures=5, window_seconds=900.0)


def read_expiry(accounts: DevopsAccounts, form: dict[str, str]) -> date | None:
    """Ablaufdatum aus dem Formular, leer = keins; ``ValueError``, wenn es kein Datum ist oder
    in der Vergangenheit liegt."""
    if not form.get("expires_on", "").strip():
        return None
    expires_on = parse_day(form["expires_on"])
    if expires_on < accounts.today():
        raise ValueError("Das Ablaufdatum liegt in der Vergangenheit")
    return expires_on


def _audit_name(ctx: PortalContext, request: Request, username: str, name: str) -> None:
    ctx.audit.record(
        username,
        _client_ip(request),
        "Eigenes Azure-DevOps-Konto setzen",
        target=f"{username}: {name}",
    )


def save_token(
    ctx: PortalContext,
    accounts: DevopsAccounts,
    client: WorkItemClient,
    throttle: LoginThrottle,
    request: Request,
    user: User,
    form: dict[str, str],
) -> str:
    """Prüft ein neues Zugriffstoken (Felder ``pat`` und ``expires_on``) gegen Azure DevOps und
    speichert es mit dem Konto, das Azure DevOps dazu nennt. Liefert den Schlüssel der Meldung
    (``_FLASH_MESSAGES``); alles außer ``devops_saved`` heißt: nichts gespeichert. Der eine Weg
    für „Konto“ und für den Einrichtungs-Dialog (seit 4.10.0)."""
    try:
        expires_on = read_expiry(accounts, form)
    except ValueError:
        return "devops_day"
    try:
        value = check_pat(form.get("pat", ""))
    except ValueError:
        return "devops_invalid"
    if not accounts.secure:
        return "devops_http"
    attempt = f"devops:{user.id}"
    if not throttle.try_acquire(attempt):
        return "devops_throttled"
    name, problem = _checked_account(client, value)
    if problem:
        return problem
    # Erst das Konto, dann das Token: Scheitert das Verschlüsseln, steht das Konto
    # wieder wie vorher, und gespeichert ist nichts.
    before = ctx.repository.azdo_name_of(user.username)
    try:
        ctx.repository.set_azdo_name(user.username, name)
    except ValueError:
        return "devops_account_unread"
    try:
        accounts.set(user.id, value, expires_on)
    except SecretError as exc:
        logger.error("Azure-DevOps-Token nicht gespeichert: %s", exc)
        ctx.repository.set_azdo_name(user.username, before)
        return "devops_unsaved"
    ctx.audit.record(
        user.username,
        _client_ip(request),
        "Azure-DevOps-Token hinterlegen",
        target=user.username,
    )
    throttle.release(attempt)
    if name != before:
        _audit_name(ctx, request, user.username, name)
    return "devops_saved"


def create_router(
    ctx: PortalContext,
    accounts: DevopsAccounts,
    work_items: WorkItemClient | None,
    throttle: LoginThrottle | None = None,
) -> APIRouter:
    router = APIRouter()
    throttle = throttle or token_throttle()

    def audit_name(request: Request, username: str, name: str) -> None:
        _audit_name(ctx, request, username, name)

    @router.post("/account/devops", response_class=HTMLResponse)
    async def account_devops(request: Request) -> Response:
        """Token hinterlegen, ersetzen oder entfernen; darf auch, wer nur lesen darf. Die Meldung
        steht in der Adresse nur als Schlüssel, der Wert nirgends. Mit ``day_only`` ändert sich
        nur das Ablaufdatum des hinterlegten (seit 4.3.0).

        Ein neues Token wird nur zusammen mit dem Konto gespeichert, das Azure DevOps dazu
        nennt; sonst bleibt alles, wie es war. Beim Entfernen bleibt das Konto stehen: Andere
        weisen der Person weiter Tickets zu."""
        session = await run_in_threadpool(ctx.current_session, request)
        if session is None:
            return ctx.login_redirect("/account")
        form = await ctx.read_form(request, session.csrf_token)
        if work_items is None:
            raise StarletteHTTPException(status_code=404)
        user, client = session.user, work_items

        def handle() -> str:
            if form.get("remove") == "1":
                accounts.remove(user.id)
                ctx.audit.record(
                    user.username,
                    _client_ip(request),
                    "Azure-DevOps-Token entfernen",
                    target=user.username,
                )
                return "devops_removed"
            if form.get("day_only"):
                try:
                    expires_on = read_expiry(accounts, form)
                except ValueError:
                    return "devops_day"
                if not accounts.set_expiry(user.id, expires_on):
                    return "devops_invalid"
                day = f"{expires_on:%d.%m.%Y}" if expires_on else "ohne Datum"
                note = f"{user.username} ({day})"
                ctx.audit.record(
                    user.username,
                    _client_ip(request),
                    "Azure-DevOps-Token: Ablauf ändern",
                    target=note,
                )
                return "devops_day_saved"
            return save_token(ctx, accounts, client, throttle, request, user, form)

        return ctx.redirect(f"/account?msg={await run_in_threadpool(handle)}#devops")

    @router.post("/account/devops-name", response_class=HTMLResponse)
    async def account_devops_name(request: Request) -> Response:
        """Das eigene Konto in Azure DevOps mit dem eigenen Token neu lesen (seit 4.6.0). Es gilt
        immer für die angemeldete Person; darf auch, wer nur lesen darf. Von Hand lässt sich das
        Konto nicht mehr eintragen: Alles außer ``read`` wird abgelehnt."""
        session = await run_in_threadpool(ctx.current_session, request)
        if session is None:
            return ctx.login_redirect("/account")
        form = await ctx.read_form(request, session.csrf_token)
        if work_items is None:
            raise StarletteHTTPException(status_code=404)
        user, client = session.user, work_items

        def handle() -> str:
            if form.get("read") != "1":
                return "devops_name_manual"
            if not accounts.has(user.id):
                return "devops_name_no_token"
            if not throttle.try_acquire(f"devops:{user.id}"):
                return "devops_throttled"
            try:
                name = " ".join(_account_of(accounts.client_for(user.id, client)).split())
            except (AzureDevOpsError, SecretError) as exc:
                logger.error(
                    "Azure-DevOps-Token von Benutzer %d nicht lesbar (%s)", user.id, _brief(exc)
                )
                return "devops_name_unread"
            if not name:
                return "devops_name_unread"
            # Ohne Domäne nimmt „Zugewiesen an“ das Konto nicht sicher an: nicht übernommen.
            if not is_qualified(name):
                return "devops_name_read_plain"
            before = ctx.repository.azdo_name_of(user.username)
            try:
                ctx.repository.set_azdo_name(user.username, name)
            except ValueError:
                return "devops_name_unread"
            if name != before:
                audit_name(request, user.username, name)
            return "devops_name_read"

        return ctx.redirect(f"/account?msg={await run_in_threadpool(handle)}#devops")

    return router
