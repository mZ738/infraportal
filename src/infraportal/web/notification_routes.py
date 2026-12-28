"""Portal: hängt die Seiten der Benachrichtigungen ein (bis 4.1 in web/app.py)."""

from __future__ import annotations

from fastapi import FastAPI

from ..notifications.web import admin as notifications_admin
from ..notifications.web import subscriptions as notifications_web
from ..notifications.web import weekly as notifications_weekly
from ..notifications.web.context import NotificationsContext
from .apps import Apps
from .context import PortalContext


def notifications_context(ctx: PortalContext) -> NotificationsContext:
    """Was die Seiten der Benachrichtigungen vom Portal bekommen; auch für den
    Einrichtungs-Dialog, der ein Ziel auf demselben Weg anlegt (setup_wizard.py)."""
    return NotificationsContext(
        settings=ctx.settings,
        database=ctx.database,
        audit=ctx.audit,
        suggestion_store=ctx.suggestion_store,
        current_session=ctx.current_session,
        admin_session=ctx.admin_session,
        render=ctx.render,
        read_form=ctx.read_form,
        redirect=ctx.redirect,
        login_redirect=ctx.login_redirect,
    )


def include_notifications(app: FastAPI, ctx: PortalContext, apps: Apps) -> None:
    # Seit 3.44.0: eigene Ziele und Abonnements; braucht die Anwendung Monitoring.
    notify_ctx = notifications_context(ctx)
    app.include_router(notifications_web.create_router(notify_ctx, apps.monitoring, apps.tasks))
    app.include_router(notifications_admin.create_router(notify_ctx, apps.monitoring))
    app.include_router(notifications_weekly.create_router(notify_ctx, apps.monitoring))
