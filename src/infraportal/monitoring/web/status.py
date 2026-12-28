"""Monitoring: Knopf „Grafana“ mit Anmeldung (seit 3.38.0) und Seite „Zustand“ mit Abgleich."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from ...ui.kit import SessionDep, posted, require_write
from .. import grafana, grafana_login, watchdog
from ..alertmanager import BundleError, parse_time, prometheus_state
from ..generate import prometheus_auth
from .context import MonitoringContext
from .silences import may_broad, require_broad


def create_router(ctx: MonitoringContext) -> APIRouter:
    """Grafana-Weiterleitung, Grafana-Anmeldung und die Seite „Zustand“."""
    router = APIRouter()
    settings, client, service = ctx.settings, ctx.client, ctx.service
    render, redirect, note, require_bundle = ctx.render, ctx.redirect, ctx.note, ctx.require_bundle

    # -- Grafana (seit 3.38.0) -------------------------------------------------------------

    @router.get("/grafana")
    def open_grafana() -> Response:
        """Knopf „Grafana“: Grafana meldet von selbst über ``/grafana/authorize`` an."""
        if not settings.monitoring.grafana:
            raise StarletteHTTPException(status_code=404)
        return RedirectResponse(settings.monitoring.grafana_public_url + "/", status_code=303)

    @router.get("/grafana/authorize", response_class=HTMLResponse)
    def grafana_authorize(request: Request, session: SessionDep) -> Response:
        user = session.user
        try:
            target = grafana_login.authorize_redirect(
                settings.monitoring,
                dict(request.query_params),
                user_id=user.id,
                login=user.username,
                name=user.label,
            )
        except grafana_login.LoginError as exc:
            # Nie zurück an eine ungeprüfte Adresse: Der Fehler steht hier.
            return render(
                request,
                "error.html",
                session,
                status_code=400,
                status=400,
                message=f"Anmeldung an Grafana abgelehnt: {exc}",
            )
        note(request, session, "Anmeldung an Grafana", user.username)
        return RedirectResponse(target, status_code=303)

    # -- Zustand ---------------------------------------------------------------------------

    @router.get("/status", response_class=HTMLResponse)
    def status_page(request: Request, session: SessionDep) -> Response:
        am_status: dict[str, object] = {}
        am_error = prom_error = ""
        prom = None
        if settings.monitoring.enabled:
            try:
                am_status = client.status()
            except BundleError as exc:
                am_error = str(exc)
            try:
                prom = prometheus_state(
                    settings.monitoring.prometheus_url,
                    headers=prometheus_auth(settings.monitoring),
                )
            except BundleError as exc:
                prom_error = str(exc)
        version_info = am_status.get("versionInfo") if isinstance(am_status, dict) else None
        grafana_state = grafana.health(settings.monitoring) if settings.monitoring.grafana else None
        return render(
            request,
            "status.html",
            session,
            state=service.state,
            can_sync=may_broad(request),
            monitoring=settings.monitoring,
            am_version=(version_info or {}).get("version", "")
            if isinstance(version_info, dict)
            else "",
            am_started=parse_time(str(am_status.get("uptime") or ""))
            if isinstance(am_status, dict)
            else None,
            am_error=am_error,
            prom=prom,
            prom_error=prom_error,
            grafana_state=grafana_state,
            grafana_restart=bool(
                grafana_state and grafana.restart_needed(settings.monitoring, grafana_state)
            ),
            grafana_restart_hint=grafana.RESTART_HINT,
            # Seit 4.13.0, nur unter Windows: was der Wächter der Dienste getan hat.
            watch=watchdog.view(settings.monitoring, request.app.state.watchdog.state),
            watch_attempts=watchdog.MAX_ATTEMPTS,
        )

    @router.post("/status/sync", response_class=HTMLResponse)
    async def sync_now(request: Request, session: SessionDep) -> Response:
        require_write(request)
        # Seit 4.7.1: Der Abgleich schreibt die Konfiguration aller Sachgebiete neu.
        require_broad(may_broad(request))
        await posted(request, session)
        require_bundle()

        def handle() -> Response:
            state = service.sync(force_reload=True)
            note(request, session, "Monitoring abgleichen", state.digest)
            return redirect("/status", "synced" if state.ok else "sync_failed")

        return await run_in_threadpool(handle)

    return router
