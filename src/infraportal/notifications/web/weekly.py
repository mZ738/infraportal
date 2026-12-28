"""Seiten der Wochenübersicht (seit 3.44.0): Vorschau für sich selbst, „Jetzt senden“ für Admins."""

from __future__ import annotations

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import HTMLResponse, Response
from starlette.concurrency import run_in_threadpool

from ...audit import note as audit_note
from .context import NotificationsContext


def create_router(ctx: NotificationsContext, monitoring_app: FastAPI | None) -> APIRouter:
    router = APIRouter()
    if monitoring_app is None:
        return router
    service = monitoring_app.state.service

    @router.get("/account/notifications/weekly", response_class=HTMLResponse)
    def weekly_preview(request: Request) -> Response:
        session = ctx.current_session(request)
        if session is None:
            return ctx.login_redirect("/account/notifications/weekly")
        runner = service.weekly
        digest = runner.preview(service.subscriptions.for_user(session.user.id))
        return ctx.render(
            request,
            "notification_weekly.html",
            session,
            active="notifications",
            digest=digest,
            schedule=runner.schedule_text(),
        )

    @router.post("/admin/notifications/weekly/send", response_class=HTMLResponse)
    async def weekly_send(request: Request) -> Response:
        session = await run_in_threadpool(ctx.admin_session, request)
        if session is None:
            return ctx.login_redirect("/admin/notifications")
        await ctx.read_form(request, session.csrf_token, max_fields=4)
        summary = await run_in_threadpool(service.weekly.send_now)
        await run_in_threadpool(
            audit_note,
            request,
            ctx.audit,
            session.user.username,
            "Benachrichtigung: Wochenübersicht jetzt senden",
            target=summary,
        )
        return ctx.redirect("/admin/notifications?msg=notif_weekly_sent#wochenuebersicht")

    return router
