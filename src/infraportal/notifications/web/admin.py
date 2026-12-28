"""Verwaltung → Benachrichtigungen (seit 3.44.0): alle Ziele und Abonnements auf einen Blick.

Ändern und Anlegen im Namen eines Benutzers oder für ein Ziel der Verwaltung laufen über die
Seiten in ``subscriptions.py`` (``/admin/notifications/users/<id>``,
``/admin/notifications/targets/<id>``).
"""

from __future__ import annotations

from collections import Counter

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import HTMLResponse, Response

from ...db import utc_now
from ...monitoring.receivers import KIND_TITLES
from ..areas import AREAS
from ..routing import Personal
from .context import NotificationsContext


def create_router(ctx: NotificationsContext, monitoring_app: FastAPI | None) -> APIRouter:
    router = APIRouter()
    if monitoring_app is None:
        return router
    service = monitoring_app.state.service

    @router.get("/admin/notifications", response_class=HTMLResponse)
    def notifications_admin(request: Request) -> Response:
        session = ctx.admin_session(request)
        if session is None:
            return ctx.login_redirect("/admin/notifications")
        items = service.subscriptions.everything()
        recipients = service.subscriptions.recipients()
        users = sorted(
            ((user_id, r) for user_id, r in recipients.items()),
            key=lambda pair: pair[1].username.casefold(),
        )
        per_user = Counter(item.user_id for item in items if item.user_id is not None)
        per_target = Counter(
            item.monitor_receiver_id for item in items if item.monitor_receiver_id is not None
        )
        runner = service.weekly
        return ctx.render(
            request,
            "admin_notifications.html",
            session,
            weekly_schedule=runner.schedule_text(),
            weekly_next=runner.next_slot(utc_now()),
            weekly_targets=len(runner.targets()),
            weekly_runs=runner.log.recent(20),
            active="admin",
            admin_tab="notifications",
            users=users,
            per_user=per_user,
            per_target=per_target,
            # Seit 3.72.0: wie im Alertmanager. Ausgeschaltete, wöchentliche und Abonnements
            # eines Ereignisses grenzen die Alarme eines Ziels nicht ein.
            narrowed=Personal(subscriptions=items).monitor_receivers_with_subscriptions(),
            per_area=Counter(item.area for item in items),
            notif_areas=AREAS,
            targets=service.receivers.list(),
            user_receivers=service.user_receivers.everything(),
            subscriptions=items,
            kind_titles=KIND_TITLES,
            usernames={user_id: r.username for user_id, r in recipients.items()},
        )

    return router
