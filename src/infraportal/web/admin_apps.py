"""Verwaltung: Anwendungen ein- und ausschalten, Reihenfolge und Gruppen.

Bis 3.15 in admin_settings.py; mit den Gruppen (3.16.0) ein eigenes Modul.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from ..config import (
    APPS_DISABLED_KEY,
    APPS_ORDER_KEY,
    KNOWN_APPS,
    MAX_TILE_DESCRIPTION,
    MAX_TILE_GROUP,
    MAX_TILE_TITLE,
)
from ..repository import Session
from ..security import tokens_equal
from .common import _client_ip, logger
from .context import PortalContext


def create_router(ctx: PortalContext) -> APIRouter:
    router = APIRouter()
    settings = ctx.settings
    host = ctx.host
    audit = ctx.audit
    settings_store = ctx.settings_store
    admin_session = ctx.admin_session
    render = ctx.render
    redirect = ctx.redirect
    login_redirect = ctx.login_redirect
    if host is None:
        # Ohne Host (Tests einzelner Seiten) gibt es keine Einstellungen im Portal.
        return router

    def apps_page(
        request: Request,
        session: Session,
        *,
        enabled: Sequence[str] | None = None,
        order: Sequence[str] | None = None,
        groups: Mapping[str, str] | None = None,
        texts: Mapping[str, tuple[str, str]] | None = None,
        error: str | None = None,
        status_code: int = 200,
    ) -> Response:
        chosen = set(settings.enabled_apps if enabled is None else enabled)
        known = {a.id: a for a in settings.all_apps}
        defaults = {a.id: a.group for a in KNOWN_APPS}
        shipped = {a.id: a for a in KNOWN_APPS}
        # Eigener Titel und eigene Beschreibung; leer heißt Vorgabe (grau im Feld).
        own = {
            a.id: (
                "" if known[a.id].title == a.title else known[a.id].title,
                "" if known[a.id].description == a.description else known[a.id].description,
            )
            for a in KNOWN_APPS
        }
        rows = [
            {
                "id": app_id,
                "title": known[app_id].title,
                "description": known[app_id].description,
                "enabled": app_id in chosen,
                "group": (groups or {}).get(app_id, known[app_id].group),
                "group_default": defaults[app_id],
                "own_title": (texts or own).get(app_id, ("", ""))[0],
                "own_description": (texts or own).get(app_id, ("", ""))[1],
                "title_default": shipped[app_id].title,
                "description_default": shipped[app_id].description,
            }
            for app_id in (order or settings.app_order or tuple(known))
        ]
        names = dict.fromkeys([*defaults.values(), *(str(row["group"]) for row in rows)])
        return render(
            request,
            "admin_apps.html",
            session,
            active="admin",
            admin_tab="apps",
            app_rows=rows,
            group_names=[name for name in names if name],
            max_group=MAX_TILE_GROUP,
            max_title=MAX_TILE_TITLE,
            max_description=MAX_TILE_DESCRIPTION,
            error=error,
            status_code=status_code,
        )

    @router.get("/admin/apps", response_class=HTMLResponse)
    def admin_apps(request: Request) -> Response:
        """Anwendungen ein- und ausschalten, Reihenfolge (seit 1.40.0)."""
        session = admin_session(request)
        if session is None:
            return login_redirect("/admin/apps")
        return apps_page(request, session)

    @router.post("/admin/apps", response_class=HTMLResponse)
    async def admin_apps_save(request: Request) -> Response:
        session = await run_in_threadpool(admin_session, request)
        if session is None:
            return login_redirect("/admin/apps")
        known_ids = [a.id for a in KNOWN_APPS]
        async with request.form(
            max_files=0, max_fields=4 * len(known_ids) + 4, max_part_size=600
        ) as form:
            token = form.get("csrf_token")
            ticked = [v for v in form.getlist("enabled") if isinstance(v, str)]
            move = form.get("move")
            entered = {
                app_id: " ".join(value.split())
                for app_id in known_ids
                if isinstance(value := form.get(f"group:{app_id}"), str)
            }
            texts = {
                app_id: (" ".join(title.split()), " ".join(description.split()))
                for app_id in known_ids
                if isinstance(title := form.get(f"title:{app_id}"), str)
                and isinstance(description := form.get(f"description:{app_id}"), str)
            }
        if not tokens_equal(token if isinstance(token, str) else "", session.csrf_token):
            raise StarletteHTTPException(status_code=403)

        def handle() -> Response | None:
            """Prüfen, speichern, protokollieren; ``None`` heißt: gespeichert, neu aufbauen."""
            actor, ip = session.user.username, _client_ip(request)
            order = list(settings.app_order or known_ids)
            enabled = [app_id for app_id in order if app_id in set(ticked)]
            if isinstance(move, str) and move:
                direction, _, target = move.partition(":")
                if target not in order or direction not in ("up", "down"):
                    raise StarletteHTTPException(status_code=400)
                index = order.index(target)
                other = index - 1 if direction == "up" else index + 1
                if 0 <= other < len(order):
                    order[index], order[other] = order[other], order[index]
            problem = ""
            if not enabled:
                problem = "Mindestens eine Anwendung muss eingeschaltet bleiben."
            elif any(len(name) > MAX_TILE_GROUP for name in entered.values()):
                problem = f"Der Name einer Gruppe hat höchstens {MAX_TILE_GROUP} Zeichen."
            elif any(len(title) > MAX_TILE_TITLE for title, _ in texts.values()):
                problem = f"Der Titel einer Anwendung hat höchstens {MAX_TILE_TITLE} Zeichen."
            elif any(len(text) > MAX_TILE_DESCRIPTION for _, text in texts.values()):
                problem = f"Eine Beschreibung hat höchstens {MAX_TILE_DESCRIPTION} Zeichen."
            if problem:
                return apps_page(
                    request,
                    session,
                    enabled=enabled,
                    order=order,
                    groups=entered,
                    texts=texts,
                    error=problem,
                    status_code=400,
                )
            disabled = [app_id for app_id in known_ids if app_id not in enabled]
            # Die mitgelieferte Reihenfolge speichert das Portal nicht: Neue Anwendungen
            # folgen dann einfach am Ende.
            values = {
                APPS_DISABLED_KEY: ",".join(disabled),
                APPS_ORDER_KEY: "" if order == known_ids else ",".join(order),
            }
            # Die Vorgabe speichert das Portal nicht; ein Feld, das fehlt, ändert nichts.
            for app in KNOWN_APPS:
                if app.id in entered:
                    name = entered[app.id]
                    values[app.group_key] = "" if name.casefold() == app.group.casefold() else name
            # Titel und Beschreibung der Kachel (seit 3.19.0 hier, bis dahin je Anwendung).
            for app in KNOWN_APPS:
                if app.id in texts:
                    title, description = texts[app.id]
                    values[app.title_key] = "" if title == app.title else title
                    values[app.description_key] = (
                        "" if description == app.description else description
                    )
            stored = settings_store.values()
            changes = {k: v for k, v in values.items() if stored.get(k, "") != v}
            if not changes:
                return redirect(f"/admin/apps?msg=settings_unchanged{moved}")
            settings_store.replace(changes, actor)
            if APPS_DISABLED_KEY in changes:
                audit.record(
                    actor,
                    ip,
                    "Anwendungen ein-/ausschalten",
                    target="aus: " + (", ".join(disabled) or "keine"),
                )
            if APPS_ORDER_KEY in changes:
                audit.record(actor, ip, "Reihenfolge der Anwendungen", target=", ".join(order))
            regrouped = [
                f"{app.id}: {values[app.group_key] or app.group}"
                for app in KNOWN_APPS
                if app.group_key in changes
            ]
            if regrouped:
                audit.record(actor, ip, "Gruppen der Anwendungen", target="; ".join(regrouped))
            renamed = [
                app.id
                for app in KNOWN_APPS
                if app.title_key in changes or app.description_key in changes
            ]
            if renamed:
                audit.record(actor, ip, "Titel der Anwendungen", target=", ".join(renamed))
            logger.info(
                "Anwendungen durch %s geändert: aus=%s, Reihenfolge=%s", actor, disabled, order
            )
            return None

        # Nach einem Pfeil bleibt die verschobene Anwendung in der schmalen Ansicht aufgeklappt.
        target = move.partition(":")[2] if isinstance(move, str) else ""
        moved = f"&open={target}#app-{target}" if target in known_ids else ""
        answer = await run_in_threadpool(handle)
        if answer is not None:
            return answer
        try:
            await host.reload()
        except Exception:
            logger.exception("Auswahl der Anwendungen gespeichert, Neuaufbau fehlgeschlagen")
            return redirect("/admin/apps?msg=settings_saved_restart")
        return redirect(f"/admin/apps?msg=apps_saved{moved}")

    return router
