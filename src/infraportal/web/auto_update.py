"""Automatisches Update in der Oberfläche: Meldung, Karte in der Verwaltung, Knöpfe der Admins.

Termin und Plan hält ``autoupdateplan.py``; installieren tut die Aufgabe der Aufgabenplanung.
Ohne ``AUTO_UPDATE_DIR`` gibt es hier nichts zu sehen, und die Route antwortet mit 404.
"""

from __future__ import annotations

from collections.abc import Callable

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from ..audit import note as audit_note
from ..autoupdateplan import AutoUpdate, GoneError, PlanError, View
from ..config import Settings
from ..db import Database
from ..personalnotice import Send
from .apps import Apps
from .common import _FLASH_MESSAGES
from .context import PortalContext
from .default_target import notice_sender

PATH = "/admin/settings/auto-update"

MESSAGES: dict[str, tuple[str, str]] = {
    "auto_update_paused": (
        "success",
        "Das Update ist ausgesetzt. Dieses Paket wird erst nach „Fortsetzen“ installiert.",
    ),
    "auto_update_resumed": ("success", "Das Update ist wieder geplant."),
    "auto_update_now": (
        "success",
        "Das Update beginnt in wenigen Minuten. Das Portal ist dann kurz nicht erreichbar.",
    ),
    "auto_update_retry": ("success", "Das Update ist noch einmal geplant."),
    "auto_update_gone": (
        "warning",
        "Nichts geändert: Der Stand hat sich inzwischen geändert. Bitte die Angaben unten prüfen.",
    ),
    "auto_update_confirm": ("warning", "Bitte zum Starten das Kästchen ankreuzen."),
    "auto_update_failed": (
        "error",
        "Nichts geändert: Der Plan für die Aufgabe ist nicht schreibbar. Bitte die Rechte des "
        "Ordners prüfen.",
    ),
}
_FLASH_MESSAGES.update(MESSAGES)

ACTIONS = {
    "pause": ("Automatisches Update ausgesetzt", "auto_update_paused"),
    "resume": ("Automatisches Update fortgesetzt", "auto_update_resumed"),
    "now": ("Automatisches Update sofort gestartet", "auto_update_now"),
    "retry": ("Automatisches Update erneut geplant", "auto_update_retry"),
}


def service(ctx: PortalContext) -> AutoUpdate:
    """Für Anzeige und Aktionen; Ergebnisse meldet nur der Hintergrundlauf."""
    return AutoUpdate(ctx.settings, ctx.database, None)


def background_service(settings: Settings, database: Database, apps: Apps) -> AutoUpdate:
    """Für den Hintergrundlauf, mit Versand an die Standardziele der Admins."""
    send: Send | None = None
    if apps.monitoring is not None:
        send = notice_sender(
            settings,
            apps.monitoring.state.service.user_receivers,
            area="portal",
            title="Automatisches Update",
        )
    return AutoUpdate(settings, database, send)


def view(ctx: PortalContext) -> View | None:
    """Die Karte unter Verwaltung → Allgemein; None ohne ``AUTO_UPDATE_DIR``."""
    updates = service(ctx)
    return updates.view() if updates.available else None


def install(app: FastAPI, ctx: PortalContext) -> Callable[[], str]:
    """Hängt die Route ein und liefert die Meldung für den Streifen unter der Portalleiste."""
    router = APIRouter()
    updates = service(ctx)

    @router.post(PATH)
    async def act(request: Request) -> Response:
        session = await run_in_threadpool(ctx.admin_session, request)
        if session is None:
            return ctx.login_redirect("/admin/settings")
        form = await ctx.read_form(request, session.csrf_token, max_fields=5)
        name = form.get("action", "")
        if not updates.available or name not in ACTIONS:
            raise StarletteHTTPException(status_code=404)
        title, message = ACTIONS[name]
        if name == "now" and form.get("confirm") != "1":
            return ctx.redirect(_page("auto_update_confirm"))
        run = {
            "pause": updates.pause,
            "resume": updates.resume,
            "now": updates.start_now,
            "retry": updates.retry,
        }[name]

        def apply() -> str:
            target, outcome, result = "", "ok", message
            try:
                target = run(form.get("sha256", ""))
            except GoneError:
                outcome, result = "abgelehnt", "auto_update_gone"
            except PlanError:
                outcome, result = "Fehler", "auto_update_failed"
            audit_note(
                request, ctx.audit, session.user.username, title, target=target, outcome=outcome
            )
            return result

        return ctx.redirect(_page(await run_in_threadpool(apply)))

    app.include_router(router)
    return lambda: updates.notice(with_version=True)


def _page(message: str) -> str:
    return f"/admin/settings?msg={message}#automatisches-update"
