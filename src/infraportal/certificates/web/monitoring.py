"""Reiter Überwachung: welches Zertifikat liefern die Adressen aus."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from ...config import FIREWALL_APP
from ...crosslinks import servers_for_target
from ...fielderrors import Collector, FormError
from ...ui.kit import SessionDep, recorded, sees
from ..monitoring import MonitorService, TargetError, normalize_host, parse_port
from .common import ViewerDep, _form_str
from .context import WebContext

logger = logging.getLogger(__name__)

_STATUS_ORDER = {
    "unknown": 0,
    "other": 1,
    "unreachable": 2,
    "blocked": 3,
    "new": 4,
    "paused": 5,
    "ok": 6,
}


def create_router(ctx: WebContext) -> APIRouter:
    router = APIRouter()
    read_form = ctx.read_form
    render = ctx.render
    redirect = ctx.redirect

    def service() -> MonitorService:
        if ctx.monitor is None or not ctx.settings.monitoring.enabled:
            raise StarletteHTTPException(status_code=404)
        return ctx.monitor

    def page(
        request: Request,
        session,
        *,
        error: ValueError | str | None = None,
        status_code: int = 200,
    ) -> Response:
        monitor = service()
        views = sorted(
            monitor.views(),
            key=lambda v: (_STATUS_ORDER.get(v.status, 9), v.target.host, v.target.port),
        )
        counts: dict[str, int] = {}
        for view in views:
            counts[view.status] = counts.get(view.status, 0) + 1
        # Spalte Server (seit 1.28.0): nur mit Firewall-Management und Zugang dazu.
        sees_firewall = sees(request, FIREWALL_APP)
        servers = None
        if ctx.firewall_servers is not None and sees_firewall:
            refs = ctx.firewall_servers()
            servers = {
                view.target.id: servers_for_target(view.target.host, view.target.address, refs)
                for view in views
            }
        return render(
            request,
            "monitoring.html",
            session,
            views=views,
            servers=servers,
            host_suggestions=ctx.system_fqdns() if ctx.system_fqdns is not None else [],
            firewall_app=FIREWALL_APP,
            counts=counts,
            config=monitor.settings,
            running=monitor.running,
            last_run=monitor.last_run(),
            error=error,
            status_code=status_code,
        )

    @router.get("/monitoring", response_class=HTMLResponse)
    def monitoring_overview(request: Request, session: ViewerDep) -> Response:
        return page(request, session)

    @router.post("/monitoring/run", response_class=HTMLResponse)
    async def monitoring_run(request: Request, session: SessionDep) -> Response:
        monitor = service()
        async with read_form(request, session.csrf_token):
            pass
        # Im Hintergrund: Mit vielen nicht erreichbaren Zielen dauert ein Lauf Minuten, und ein
        # Proxy davor (z. B. mit 100 Sekunden Zeitgrenze) bräche die Anfrage ab.
        started = monitor.start_background(force=True, actor=session.user.username)
        await run_in_threadpool(
            ctx.note,
            request,
            session,
            "Überwachung jetzt prüfen",
            "gestartet" if started else "läuft schon",
        )
        return redirect(f"/monitoring?msg={'run_started' if started else 'run_busy'}")

    @router.post("/monitoring/targets", response_class=HTMLResponse)
    async def monitoring_add(request: Request, session: SessionDep) -> Response:
        monitor = service()
        async with read_form(request, session.csrf_token) as form:
            host = _form_str(form.get("host"))
            port = _form_str(form.get("port"))
            certificate_raw = _form_str(form.get("certificate_id"))
            back = _form_str(form.get("back"))

        def handle() -> Response:
            certificate_id: int | None = None
            if certificate_raw:
                if not (certificate_raw.isascii() and certificate_raw.isdigit()) or (
                    len(certificate_raw) > 9
                ):
                    raise StarletteHTTPException(status_code=400)
                certificate_id = ctx.load_certificate(int(certificate_raw)).id
            # Erst die Eingaben prüfen, damit der Fehler am Feld steht (seit 1.24.0).
            errors = Collector()
            with errors.field("host"):
                normalize_host(host)
            with errors.field("port"):
                parse_port(port)
            try:
                errors.raise_if_any()
                monitor.add_manual(
                    host, port, actor=session.user.username, certificate_id=certificate_id
                )
            except (TargetError, FormError) as exc:
                return page(request, session, error=exc, status_code=400)
            ctx.note(request, session, "Überwachungsziel anlegen", f"{host.strip()}:{port.strip()}")
            if certificate_id is not None and back == "certificate":
                return redirect(f"/certificates/{certificate_id}?msg=target_added")
            return redirect("/monitoring?msg=target_added")

        return await run_in_threadpool(handle)

    async def change(request: Request, session, target_id: int, action: str) -> Response:
        monitor = service()
        async with read_form(request, session.csrf_token) as form:
            confirmed = _form_str(form.get("confirm")) == "1"

        def handle() -> Response:
            if action == "delete":
                # Seit 1.24.0 nur mit angehakter Bestätigung.
                if not confirmed:
                    return page(
                        request, session, error="Bitte das Löschen bestätigen.", status_code=400
                    )
                # Seit 3.71.0: der Eintrag in der Transaktion der Löschung. Sie schreibt
                # ihn auch, wenn sie nichts trifft; deshalb vorher prüfen, ob es das von Hand
                # eingetragene Ziel gibt (bisher: 404 ohne Eintrag).
                found = monitor.get(target_id)
                if found is None or found.origin != "manual":
                    raise StarletteHTTPException(status_code=404)
                with recorded(
                    ctx.note, request, session, "Überwachungsziel löschen", f"Ziel {target_id}"
                ):
                    monitor.delete_manual(target_id)
                return redirect("/monitoring?msg=target_deleted")
            done = monitor.set_paused(target_id, action == "pause", actor=session.user.username)
            if not done:
                raise StarletteHTTPException(status_code=404)
            title = (
                "Überwachungsziel pausieren" if action == "pause" else "Überwachungsziel fortsetzen"
            )
            ctx.note(request, session, title, f"Ziel {target_id}")
            message = "target_paused" if action == "pause" else "target_resumed"
            return redirect(f"/monitoring?msg={message}")

        return await run_in_threadpool(handle)

    @router.post("/monitoring/targets/{target_id}/pause")
    async def monitoring_pause(request: Request, target_id: int, session: SessionDep) -> Response:
        return await change(request, session, target_id, "pause")

    @router.post("/monitoring/targets/{target_id}/resume")
    async def monitoring_resume(request: Request, target_id: int, session: SessionDep) -> Response:
        return await change(request, session, target_id, "resume")

    @router.post("/monitoring/targets/{target_id}/delete")
    async def monitoring_delete(request: Request, target_id: int, session: SessionDep) -> Response:
        return await change(request, session, target_id, "delete")

    return router
