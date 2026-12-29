"""Portal: hängt die Seiten der Benachrichtigungen ein (bis 4.1 in web/app.py)."""

from __future__ import annotations

from fastapi import FastAPI

from ..docs.workflow import WorkflowRepository
from ..git.repository import GitRepository
from ..notifications.overview import PersonalSources
from ..notifications.web import admin as notifications_admin
from ..notifications.web import subscriptions as notifications_web
from ..notifications.web import weekly as notifications_weekly
from ..notifications.web.context import NotificationsContext
from .apps import Apps
from .context import PortalContext


def personal_sources(ctx: PortalContext, apps: Apps) -> PersonalSources:
    """Zahlen aus anderen Anwendungen für den Reiter „Was bekomme ich?“."""
    docs = WorkflowRepository(ctx.database)
    git = GitRepository(ctx.database)
    return PersonalSources(
        watched_docs=(lambda user_id: len(docs.watched(user_id))) if apps.docs else None,
        watched_repos=(lambda user_id: len(git.watched_ids(user_id))) if apps.git else None,
        devops_token=ctx.devops_account if apps.devops_reminder is not None else None,
    )


def notifications_context(
    ctx: PortalContext, personal: PersonalSources | None = None
) -> NotificationsContext:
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
        personal=personal or PersonalSources(),
    )


def include_notifications(app: FastAPI, ctx: PortalContext, apps: Apps) -> None:
    # Seit 3.44.0: eigene Ziele und Abonnements; braucht die Anwendung Monitoring.
    notify_ctx = notifications_context(ctx, personal_sources(ctx, apps))
    app.include_router(notifications_web.create_router(notify_ctx, apps.monitoring, apps.tasks))
    app.include_router(notifications_admin.create_router(notify_ctx, apps.monitoring))
    app.include_router(notifications_weekly.create_router(notify_ctx, apps.monitoring))
