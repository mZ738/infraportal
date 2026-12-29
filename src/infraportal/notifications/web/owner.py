"""Was alle Seiten eines Besitzers teilen: wer, wessen, Übersicht und die Hüllen der Routen.

Ein Besitzer ist das eigene Konto (``SELF``), ein Benutzer in der Verwaltung (``USER``) oder ein
Ziel der Verwaltung (``TARGET``). ``receivers.py`` und ``subscriptions.py`` bauen darauf auf;
bis zur Aufteilung stand alles in einem ``create_router`` in ``web.py``.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from ...audit import Pending
from ...audit import note as audit_note
from ...monitoring.receivers import KIND_EMAIL, KIND_TITLES, SEVERITY_TITLES
from ...people import names
from ...repository import Session
from ...security import tokens_equal
from ..areas import AREAS
from ..overview import Overview, target_problem
from ..owner_levels import LEVEL_TITLES, ServerAlerts
from ..pages import Owner, path_id, safe_back
from ..quickchoice import HiddenHints
from ..reception import Reception
from ..store import MODE_TITLES, Subscription
from ..task_switches import TaskSwitches
from .common import (
    MAX_FORM_FIELDS,
    SELF,
    TARGET,
    USER,
    Handler,
    entry_texts,
    recorded,
)
from .context import NotificationsContext
from .report_abo import ReportAboPages

logger = logging.getLogger("infraportal.notifications.web")


class OwnerPages:
    """Dienste und Helfer, die alle Seiten eines Besitzers teilen."""

    def __init__(
        self, ctx: NotificationsContext, monitoring_app: FastAPI, tasks_app: FastAPI | None
    ) -> None:
        self.ctx = ctx
        self.switches = TaskSwitches(
            tasks_app.state.prefs if tasks_app is not None else None,
            tickets=tasks_app is not None and bool(tasks_app.state.digest_tickets),
        )
        self.alerts = ServerAlerts(ctx.database, ctx.settings)
        self.settings = ctx.settings
        self.service = monitoring_app.state.service
        self.user_receivers = self.service.user_receivers
        self.subscriptions = self.service.subscriptions
        self.admin_receivers = self.service.receivers
        self.abo_pages = ReportAboPages.of(ctx, self.service.report_abos)

    # -- wer, wessen ------------------------------------------------------------------------

    def session_for(self, request: Request, scope: str) -> Session | None:
        ctx = self.ctx
        return ctx.current_session(request) if scope == SELF else ctx.admin_session(request)

    def owner_for(self, request: Request, scope: str, session: Session) -> Owner:
        subscriptions = self.subscriptions
        if scope == SELF:
            user = session.user
            return Owner(
                base=SELF,
                title="Benachrichtigungen",
                admin=False,
                user_id=user.id,
                username=user.username,
                recipient=subscriptions.recipients().get(user.id),
            )
        if scope == USER:
            user_id = path_id(request.path_params.get("user_id"))
            found = subscriptions.recipients().get(user_id) if user_id else None
            if user_id is None or found is None:
                raise StarletteHTTPException(status_code=404)
            return Owner(
                base=USER.format(user_id=user_id),
                title=f"Benachrichtigungen von {names(self.ctx.database).text(found.username)}",
                admin=True,
                user_id=user_id,
                username=found.username,
                recipient=found,
            )
        receiver_id = path_id(request.path_params.get("receiver_id"))
        receiver = self.admin_receivers.get(receiver_id) if receiver_id else None
        if receiver is None:
            raise StarletteHTTPException(status_code=404)
        return Owner(
            base=TARGET.format(receiver_id=receiver.id),
            title=f"Abonnements des Ziels {receiver.name}",
            admin=True,
            username=receiver.name,
            monitor_receiver=receiver,
        )

    def note(
        self, request: Request, session: Session, owner: Owner, action: str, target: str
    ) -> None:
        action, target = entry_texts(session, owner, action, target)
        audit_note(request, self.ctx.audit, session.user.username, action, target=target)

    def recorded(
        self, request: Request, session: Session, owner: Owner, action: str, target: str
    ) -> AbstractContextManager[Pending]:
        """Seit 3.71.0: wie ``note``, der Eintrag aber in der Transaktion der Aktion im
        Block (``common.recorded``)."""
        return recorded(self.note, request, session, owner, action, target)

    def after_change(self) -> None:
        try:
            self.service.sync()
        except Exception:
            logger.exception("Abgleich nach Änderung einer Benachrichtigung fehlgeschlagen")

    def go(self, owner: Owner, msg: str, path: str = "", *, tab: str = "") -> Response:
        """Zurück zur Übersicht (oder ``path`` darunter); ``tab`` öffnet dort den Reiter."""
        return self.ctx.redirect(f"{owner.base}{path}?msg={msg}" + (f"#{tab}" if tab else ""))

    def reception(self, owner: Owner) -> Reception:
        """Was bei einem Benutzer ankommt; nicht für ein Ziel der Verwaltung."""
        if owner.user_id is None or owner.recipient is None:
            raise StarletteHTTPException(status_code=404)
        return Reception(
            self.service, self.ctx.database, self.settings, owner.user_id, owner.recipient
        )

    # -- Anzeige ----------------------------------------------------------------------------

    def object_labels(self, items: list[Subscription]) -> dict[str, dict[str, dict[str, str]]]:
        """Anzeige der gewählten Einträge: Bereich → Art → Kennung → Name."""
        return {
            area: {kind: dict(rows) for kind, rows in self.subscriptions.choices(area).items()}
            for area in {item.area for item in items if item.objects}
        }

    def owner_subscriptions(self, owner: Owner) -> list[Subscription]:
        if owner.is_target:
            return self.subscriptions.for_monitor_receiver(owner.monitor_receiver.id)  # type: ignore[union-attr]
        return self.subscriptions.for_user(owner.user_id)  # type: ignore[arg-type]

    def common(self, owner: Owner) -> dict[str, Any]:
        return {
            "owner": owner,
            "active": "notifications" if not owner.admin else "admin",
            "admin_tab": "notifications",
            "kind_titles": KIND_TITLES,
            "severity_titles": SEVERITY_TITLES,
            "owner_level_titles": LEVEL_TITLES,
            "mode_titles": MODE_TITLES,
            "notif_areas": AREAS,
            "bundle_enabled": self.settings.monitoring.enabled,
        }

    def received(self, owner: Owner, report_abos: Any) -> dict[str, Any]:
        """Reiter „Was bekomme ich?“; ein Ziel der Verwaltung hat ihn nicht."""
        if owner.is_target:
            return {"received": None}
        reception = self.reception(owner)
        overview = Overview(
            reception,
            HiddenHints(self.ctx.database),
            self.ctx.personal,
            base=owner.base,
            weekly=self.service.weekly.schedule_text(),
            task_prefs=self.switches.current(owner),
            task_tickets=self.switches.tickets,
            report_abos=report_abos,
        )
        return {
            "received": overview.rows(),
            "received_problem": target_problem(reception),
        }

    def overview(
        self,
        request: Request,
        session: Session,
        owner: Owner,
        *,
        values: dict[str, str] | None = None,
        error: object = None,
        status_code: int = 200,
        report: dict[str, Any] | None = None,
    ) -> Response:
        settings = self.settings
        items = self.owner_subscriptions(owner)
        own = [] if owner.is_target else self.user_receivers.for_user(owner.user_id)
        default = next((r for r in own if r.is_default), None)
        next_page = safe_back((values or request.query_params).get("next", ""), "")
        reports = self.abo_pages.context(owner, report or {})
        return self.ctx.render(
            request,
            "notifications.html",
            session,
            receivers=own,
            subscriptions=items,
            labels=self.object_labels(items),
            allowed_areas={area.key for area in owner.areas(settings)},
            values=values or {"name": "", "kind": KIND_EMAIL, "address": "", "enabled": "1"},
            error=error,
            status_code=status_code,
            task_prefs=self.switches.current(owner),
            task_tickets=self.switches.tickets,
            server_alerts=self.alerts.current(owner),
            tasks_daily_time=settings.tasks_daily_time,
            default_receiver=default,
            next_page=next_page,
            **self.received(owner, reports["report_abos"]),
            **reports,
            **self.common(owner),
        )

    # -- Hüllen der Routen ------------------------------------------------------------------

    def page(self, scope: str, build: Callable[[Request, Session, Owner], Response]) -> Handler:
        ctx = self.ctx

        async def handler(request: Request) -> Response:
            session = await run_in_threadpool(self.session_for, request, scope)
            if session is None:
                return ctx.login_redirect(request.url.path)
            owner = await run_in_threadpool(self.owner_for, request, scope, session)
            return await run_in_threadpool(build, request, session, owner)

        return handler

    def action(
        self,
        scope: str,
        build: Callable[[Request, Session, Owner, dict[str, str], list[str]], Response],
        *,
        many: bool = False,
    ) -> Handler:
        ctx = self.ctx

        async def handler(request: Request) -> Response:
            session = await run_in_threadpool(self.session_for, request, scope)
            if session is None:
                return ctx.login_redirect(request.url.path)
            objects: list[str] = []
            if many:
                async with request.form(max_files=0, max_fields=MAX_FORM_FIELDS) as form:
                    objects = [v for v in form.getlist("obj") if isinstance(v, str)]
                    fields = {k: v for k, v in form.items() if isinstance(v, str)}
                if not tokens_equal(fields.get("csrf_token"), session.csrf_token):
                    raise StarletteHTTPException(status_code=403)
            else:
                fields = await ctx.read_form(request, session.csrf_token, max_fields=12)
            owner = await run_in_threadpool(self.owner_for, request, scope, session)
            return await run_in_threadpool(build, request, session, owner, fields, objects)

        return handler

    def section(self, part: TaskSwitches | ServerAlerts) -> Callable[..., Response]:
        """Abschnitt mit eigenem Formular: Aufgaben, seit 3.66.0 auch Alarme meiner Server."""

        def save(request: Request, session: Session, owner: Owner, fields: Any, _: Any) -> Response:
            if not part.shown(owner):
                raise StarletteHTTPException(status_code=404)
            self.note(request, session, owner, part.action, part.save(owner, fields))
            if part.sync:
                self.after_change()
            return self.go(owner, part.flash, tab=part.tab)

        return save
