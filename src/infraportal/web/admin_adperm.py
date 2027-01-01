"""Verwaltung: Gruppen und Vorlagen der AD-Berechtigungen."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from .. import edits
from ..adperm.admin import KINDS as AD_ADMIN_KINDS
from ..adperm.admin import open_item as ad_open_item
from ..config import AD_APP
from ..repository import Session
from ..runtime_settings import setting_states, visible_definitions
from ..security import tokens_equal
from . import form_edits
from .common import _client_ip
from .context import PortalContext
from .settings_notes import group_notes


def create_router(ctx: PortalContext) -> tuple[APIRouter, Callable[..., Response]]:
    router = APIRouter()
    settings = ctx.settings
    host = ctx.host
    audit = ctx.audit
    settings_store = ctx.settings_store
    ad_app = ctx.ad_app
    admin_session = ctx.admin_session
    render = ctx.render
    redirect = ctx.redirect
    login_redirect = ctx.login_redirect

    # --- Verwaltung → AD-Berechtigungen ------------------------------------------------------
    # Mandanten, Applikationen, AD-Gruppen und AD-Prüfung; dazu die Einstellungen der
    # Anwendung, wie bei den anderen Anwendungen unter Verwaltung.

    def ad_admin_page(
        request: Request,
        session: Session,
        *,
        status_code: int = 200,
        drafts: Mapping[str, str] | None = None,
        **context: Any,
    ) -> Response:
        if ad_app is None:
            raise StarletteHTTPException(status_code=404)
        admin = ad_app.state.admin
        groups: dict[str, list[object]] = {}
        if host is not None:
            stored = settings_store.values()
            for state in setting_states(host.env, stored, settings.enabled_apps):
                if state.definition.app == AD_APP:
                    groups.setdefault(state.definition.group, []).append(state)
        return render(
            request,
            "admin_adperm.html",
            session,
            active="admin",
            admin_tab=AD_APP,
            tab=AD_APP,
            groups=list(groups.items()),
            notes=group_notes(settings),
            drafts=drafts or {},
            form_seen=(drafts or {}).get(edits.SEEN, "")
            or edits.mark(
                form_edits.setting_values(
                    settings_store,
                    [d for d in visible_definitions(settings.enabled_apps) if d.app == AD_APP],
                )
            ),
            tenants=admin.repository.tenants(),
            tenant_suggestions=admin.tenant_suggestions(),
            team_suggestions=admin.team_suggestions(),
            ad=settings.ad,
            status_code=status_code,
            **context,
        )

    @router.get("/admin/adperm", response_class=HTMLResponse)
    def admin_adperm(request: Request, open: str = "") -> Response:
        session = admin_session(request)
        if session is None:
            return login_redirect("/admin/adperm")
        return ad_admin_page(request, session, open_item=ad_open_item(open))

    @router.get("/admin/adperm/delete", response_class=HTMLResponse)
    def admin_adperm_delete_confirm(request: Request, what: str = "", id: str = "") -> Response:
        """Bestätigungsseite für Mandant und Applikation: nennt, was mit gelöscht wird."""
        session = admin_session(request)
        if session is None:
            return login_redirect("/admin/adperm")
        if ad_app is None:
            raise StarletteHTTPException(status_code=404)
        impact = ad_app.state.admin.impact(what, id)
        if impact is None:
            raise StarletteHTTPException(status_code=404)
        return render(
            request,
            "admin_adperm_delete.html",
            session,
            active="admin",
            admin_tab=AD_APP,
            tab=AD_APP,
            impact=impact,
            item_id=id,
        )

    @router.post("/admin/adperm/{kind}", response_class=HTMLResponse)
    async def admin_adperm_change(request: Request, kind: str) -> Response:
        session = await run_in_threadpool(admin_session, request)
        if session is None:
            return login_redirect("/admin/adperm")
        if ad_app is None or kind not in AD_ADMIN_KINDS:
            raise StarletteHTTPException(status_code=404)
        async with request.form(max_files=0, max_fields=16) as form:
            values = {k: v for k, v in form.items() if isinstance(v, str)}
        if not tokens_equal(values.get("csrf_token"), session.csrf_token):
            raise StarletteHTTPException(status_code=403)
        actor, ip = session.user.username, _client_ip(request)
        result = await run_in_threadpool(ad_app.state.admin.run, kind, values)
        outcome = "Fehler" if result.error or (result.check and not result.check[1]) else "ok"
        await run_in_threadpool(
            audit.record,
            actor,
            ip,
            f"AD-Berechtigungen: {kind}",
            target=result.target,
            outcome=outcome,
        )
        if result.message:
            # Der bearbeitete Eintrag bleibt aufgeklappt, die Seite springt zu ihm (seit 1.25.0).
            anchor = f"&open={result.open}#adperm-{result.open}" if result.open else ""
            return redirect(f"/admin/adperm?msg={result.message}{anchor}")
        return await run_in_threadpool(
            lambda: ad_admin_page(
                request,
                session,
                status_code=400 if result.error else 200,
                error=result.error,
                check=result.check,
                open_item=result.open,
                # Eingaben im Formular "Mandant anlegen" nach einem Fehler stehen lassen.
                tenant_draft=values if kind == "tenant" else {},
            )
        )

    return router, ad_admin_page
