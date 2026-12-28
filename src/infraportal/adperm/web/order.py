"""AD-Berechtigungen: der Auftrag (Auswahl, Senden, Prüfung beim Tippen)."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from starlette.concurrency import run_in_threadpool

from ...audit import note as audit_note
from ...integrations.ldap.directory import AdUser, DirectoryError
from ...repository import Session
from ...ui.kit import SessionDep
from ...ui.kit import form_str as _form_str
from ..orders import ACTIONS, OrderError, input_lines
from .common import AD_UNAVAILABLE, logger
from .context import AdpermContext


def _int(value: str | None) -> int | None:
    return int(value) if value and value.isascii() and value.isdigit() and len(value) < 10 else None


def create_router(ctx: AdpermContext) -> APIRouter:
    router = APIRouter()
    ad = ctx.ad
    repository = ctx.repository
    service = ctx.service
    render = ctx.render
    read_form = ctx.read_form
    ad_account = ctx.ad_account
    audit = ctx.audit

    def order_page(
        request: Request,
        session: Session,
        *,
        tenant_id: int | None,
        application_id: int | None,
        group_id: int | None,
        status_code: int = 200,
        **context: object,
    ) -> Response:
        tenant, application, group = repository.find(tenant_id, application_id, group_id)
        # Nach einer Auswahl steht der Fokus auf der nächsten Liste bzw. dem Eingabefeld;
        # beim ersten Aufruf nirgends.
        focus = ""
        if tenant_id is not None:
            focus = (
                "users" if group else "group" if application else "application" if tenant else ""
            )
        members: list[AdUser] | None = None
        ad_error: str | None = None
        if tenant and group and ad.configured:
            try:
                members = service.directory.members(group.name, tenant.domain)
            except DirectoryError as exc:
                ad_error = str(exc)
        return render(
            request,
            "index.html",
            session,
            status_code=status_code,
            tenants=repository.tenants(),
            tenant=tenant,
            application=application,
            group=group,
            members=members,
            ad_error=ad_error,
            start_user=ad_account(session.user.id),
            focus=focus,
            **context,
        )

    @router.get("/", response_class=HTMLResponse)
    def index(request: Request, session: SessionDep) -> Response:
        q = request.query_params
        return order_page(
            request,
            session,
            tenant_id=_int(q.get("tenant")),
            application_id=_int(q.get("application")),
            group_id=_int(q.get("group")),
        )

    @router.post("/send", response_class=HTMLResponse)
    async def send(request: Request, session: SessionDep) -> Response:
        async with read_form(request, session) as form:
            ids = [_int(_form_str(form.get(k))) for k in ("tenant", "application", "group")]
            action = _form_str(form.get("action"))
            text = _form_str(form.get("users"))

        def handle() -> Response:
            tenant, application, group = repository.find(*ids)
            start_user = ad_account(session.user.id)
            problem: str | OrderError | None = None
            if not (tenant and application and group):
                problem = "Bitte Mandant, Applikation und AD-Gruppe wählen."
            elif action not in ACTIONS:
                problem = OrderError("Bitte Hinzufügen oder Entfernen wählen.", "action")
            elif not start_user:
                problem = (
                    "Für dein Konto ist kein AD-Kontoname eingetragen. "
                    "Ein Admin trägt ihn unter Verwaltung → Benutzer ein."
                )
            if problem is None and tenant and group:
                try:
                    result = service.submit(
                        tenant,
                        group,
                        action,
                        text,
                        actor=session.user.username,
                        start_user=start_user,
                    )
                except OrderError as exc:
                    problem = exc
                else:
                    audit_note(
                        request,
                        audit,
                        session.user.username,
                        "AD-Auftrag senden",
                        target=f"{action}: {group.name}",
                    )
                    return render(
                        request,
                        "result.html",
                        session,
                        tenant=tenant,
                        application=application,
                        group=group,
                        result=result,
                    )
            return order_page(
                request,
                session,
                tenant_id=ids[0],
                application_id=ids[1],
                group_id=ids[2],
                status_code=400,
                error=problem,
                entered=text,
                action=action,
            )

        return await run_in_threadpool(handle)

    @router.post("/resolve")
    async def resolve(request: Request, session: SessionDep) -> Response:
        """Prüfung beim Tippen (optionales JavaScript); verändert nichts."""
        async with read_form(request, session) as form:
            ids = [_int(_form_str(form.get(k))) for k in ("tenant", "application", "group")]
            lines = [line for line in input_lines(_form_str(form.get("users"))) if len(line) >= 3]

        def handle() -> Response:
            tenant, _, group = repository.find(*ids)
            if tenant is None or not ad.configured:
                return JSONResponse({"results": []})
            try:
                found = [service.directory.resolve(line, tenant.domain) for line in lines[:50]]
                # Mitgliedschaft mitliefern, damit die Seite "keine Änderung" schon vorab zeigt.
                members = service.member_names(group.name, tenant.domain) if group else None
            except DirectoryError as exc:
                logger.warning("Prüfung beim Tippen gescheitert: %s", type(exc).__name__)
                return JSONResponse({"error": AD_UNAVAILABLE}, status_code=502)
            return JSONResponse(
                {
                    "results": [
                        {
                            "term": r.term,
                            "status": r.status,
                            "user": r.user.label if r.user else None,
                            "member": (r.user.sam.lower() in members)
                            if r.user and members is not None
                            else None,
                            "nested": members.get(r.user.sam.lower()) or None
                            if r.user and members is not None
                            else None,
                            "candidates": [c.label for c in r.candidates[:10]],
                        }
                        for r in found
                    ]
                }
            )

        return await run_in_threadpool(handle)

    return router
