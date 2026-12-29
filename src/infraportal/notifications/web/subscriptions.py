"""Seiten der persönlichen Benachrichtigungen (seit 3.44.0).

- ``/account/notifications``: eigene Ziele und Abonnements, Glocke (``/bell``).
- ``/admin/notifications/users/<id>``: dasselbe für einen Benutzer, durch einen Admin.
- ``/admin/notifications/targets/<id>``: Abonnements eines Ziels der Verwaltung.
- ``…/tasks`` (seit 3.47.0) und ``…/servers`` (seit 3.66.0): ``task_switches``, ``owner_levels``.
- ``…/quick`` und ``…/hint``: kurze Auswahl und Hinweis der Anwendungen (``quick.py``).
- ``…/reports/…``: Abos der Berichte (``report_abo.py``).

Hier stehen die Abonnements und die Liste aller Routen; Gemeinsames in ``owner.py``, die eigenen
Ziele in ``receivers.py``. Jede Änderung steht im Änderungsprotokoll und gleicht danach den
Alertmanager ab.
"""

from __future__ import annotations

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import HTMLResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from ...fielderrors import FormError
from ...repository import Session
from ..areas import AREAS
from ..pages import Owner, path_id, subscription_input
from ..preview import event_previews, previews
from ..store import MODE_NOW, Subscription, SubscriptionError, SubscriptionInput
from .bell import bell_toggle
from .common import SELF, TARGET, USER, Handler
from .context import NotificationsContext
from .owner import OwnerPages
from .quick import QuickPages
from .receivers import ReceiverPages


class SubscriptionPages:
    """Abonnements eines Besitzers: anlegen, ändern, löschen, ein- und ausschalten."""

    def __init__(self, pages: OwnerPages) -> None:
        self.pages = pages

    def page(
        self,
        request: Request,
        session: Session,
        owner: Owner,
        *,
        area_key: str,
        item: Subscription | None,
        values: dict[str, str],
        chosen: set[str],
        error: object = None,
        status_code: int = 200,
    ) -> Response:
        pages = self.pages
        areas = owner.areas(pages.settings)
        area = next((a for a in areas if a.key == area_key), None)
        suggestions = pages.ctx.suggestion_store.for_forms()
        return pages.ctx.render(
            request,
            "notification_subscription.html",
            session,
            item=item,
            area=area,
            area_choices=areas,
            choices=pages.subscriptions.choices(area.key) if area else {},
            previews={**previews(pages.service.rule_inputs()), **event_previews()},
            severity_short={"critical": "kritisch", "warning": "Warnung"},
            chosen=chosen,
            values=values,
            own_receivers=[] if owner.is_target else pages.user_receivers.for_user(owner.user_id),
            tenant_choices=suggestions.get("tenants", []),
            team_choices=suggestions.get("team", []),
            error=error,
            status_code=status_code,
            **pages.common(owner),
        )

    def load(self, owner: Owner, raw: object) -> Subscription:
        number = path_id(raw)
        item = self.pages.subscriptions.get(number) if number else None
        if item is None:
            raise StarletteHTTPException(status_code=404)
        if owner.is_target:
            mine = item.monitor_receiver_id == owner.monitor_receiver.id  # type: ignore[union-attr]
        else:
            mine = item.user_id == owner.user_id
        if not mine:
            raise StarletteHTTPException(status_code=404)
        return item

    @staticmethod
    def receiver_of(owner: Owner, fields: dict[str, str]) -> int:
        if owner.is_target:
            return owner.monitor_receiver.id  # type: ignore[union-attr]
        return path_id(fields.get("receiver", "")) or 0

    def new_show(self, request: Request, session: Session, owner: Owner) -> Response:
        area_key = request.query_params.get("area", "")
        default = None if owner.is_target else self.pages.user_receivers.default_for(owner.user_id)  # type: ignore[arg-type]
        values = {
            "area": area_key,
            "mode": MODE_NOW,
            "min_severity": "warning",
            "tenants": "",
            "team": "",
            "enabled": "1",
            "receiver": str(default.id) if default else "",
        }
        return self.page(
            request, session, owner, area_key=area_key, item=None, values=values, chosen=set()
        )

    def allowed_input(self, owner: Owner, data: SubscriptionInput) -> None:
        if data.area not in {area.key for area in owner.areas(self.pages.settings)}:
            raise SubscriptionError("area", "Diesen Bereich darf das Konto nicht sehen.")

    def new(
        self,
        request: Request,
        session: Session,
        owner: Owner,
        fields: dict[str, str],
        objects: list[str],
    ) -> Response:
        pages = self.pages
        data = subscription_input(fields, objects)
        try:
            self.allowed_input(owner, data)
            receiver_id = self.receiver_of(owner, fields)
            pages.subscriptions.add(
                data,
                created_by=session.user.username,
                user_id=owner.user_id,
                user_receiver_id=None if owner.is_target else receiver_id,
                monitor_receiver_id=receiver_id if owner.is_target else None,
            )
        except SubscriptionError as exc:
            return self.page(
                request,
                session,
                owner,
                area_key=data.area,
                item=None,
                values=fields,
                chosen=set(objects),
                error=FormError.one(exc.field, str(exc)),
                status_code=400,
            )
        pages.note(request, session, owner, "abonnieren", AREAS[data.area].title)
        pages.after_change()
        return pages.go(owner, "notif_sub_added", tab="abonnements")

    def show(self, request: Request, session: Session, owner: Owner) -> Response:
        item = self.load(owner, request.path_params.get("sid"))
        values = {
            "area": item.area,
            "mode": item.mode,
            "min_severity": item.min_severity,
            "tenants": ", ".join(item.tenants),
            "team": item.team,
            "enabled": "1" if item.enabled else "",
            "receiver": str(item.user_receiver_id or item.monitor_receiver_id or ""),
        }
        chosen = {f"{kind}:{key}" for kind, key in item.objects}
        return self.page(
            request,
            session,
            owner,
            area_key=item.area,
            item=item,
            values=values,
            chosen=chosen,
        )

    def save(
        self,
        request: Request,
        session: Session,
        owner: Owner,
        fields: dict[str, str],
        objects: list[str],
    ) -> Response:
        pages = self.pages
        item = self.load(owner, request.path_params.get("sid"))
        data = subscription_input({**fields, "area": item.area}, objects)
        try:
            self.allowed_input(owner, data)
            pages.subscriptions.update(item.id, data, self.receiver_of(owner, fields))
        except SubscriptionError as exc:
            return self.page(
                request,
                session,
                owner,
                area_key=item.area,
                item=item,
                values=fields,
                chosen=set(objects),
                error=FormError.one(exc.field, str(exc)),
                status_code=400,
            )
        pages.note(request, session, owner, "Abonnement ändern", item.area_title)
        pages.after_change()
        return pages.go(owner, "notif_sub_saved", tab="abonnements")

    def delete(
        self, request: Request, session: Session, owner: Owner, fields: dict[str, str], _: list[str]
    ) -> Response:
        pages = self.pages
        item = self.load(owner, request.path_params.get("sid"))
        # Seit 3.71.0: der Eintrag in der Transaktion der Löschung.
        with pages.recorded(request, session, owner, "abmelden", item.area_title):
            pages.subscriptions.delete(item.id)
        pages.after_change()
        return pages.go(owner, "notif_sub_deleted", tab="abonnements")

    def enabled(
        self, request: Request, session: Session, owner: Owner, fields: dict[str, str], _: list[str]
    ) -> Response:
        pages = self.pages
        item = self.load(owner, request.path_params.get("sid"))
        enable = not item.enabled
        pages.subscriptions.set_enabled(item.id, enable)
        what = "Abonnement einschalten" if enable else "Abonnement ausschalten"
        pages.note(request, session, owner, what, item.area_title)
        pages.after_change()
        return pages.go(owner, "notif_sub_on" if enable else "notif_sub_off", tab="abonnements")


def create_router(
    ctx: NotificationsContext, monitoring_app: FastAPI | None, tasks_app: FastAPI | None = None
) -> APIRouter:
    router = APIRouter()
    if monitoring_app is None:
        return router
    pages = OwnerPages(ctx, monitoring_app, tasks_app)
    receivers = ReceiverPages(pages)
    subs = SubscriptionPages(pages)
    quick = QuickPages(pages, subs.page)
    page, action = pages.page, pages.action

    for scope in (SELF, USER, TARGET):
        routes: list[tuple[str, str, Handler]] = [
            ("GET", "", page(scope, pages.overview)),
            ("GET", "/subscriptions/new", page(scope, subs.new_show)),
            ("POST", "/subscriptions/new", action(scope, subs.new, many=True)),
            ("GET", "/subscriptions/{sid}", page(scope, subs.show)),
            ("POST", "/subscriptions/{sid}", action(scope, subs.save, many=True)),
            ("POST", "/subscriptions/{sid}/delete", action(scope, subs.delete)),
            ("POST", "/subscriptions/{sid}/enabled", action(scope, subs.enabled)),
        ]
        if scope != TARGET:
            routes += [
                ("POST", "/receivers/new", action(scope, receivers.new)),
                ("GET", "/receivers/{rid}", page(scope, receivers.show)),
                ("POST", "/receivers/{rid}", action(scope, receivers.save)),
                ("POST", "/receivers/{rid}/delete", action(scope, receivers.delete)),
                ("POST", "/receivers/{rid}/default", action(scope, receivers.default)),
                ("POST", "/receivers/{rid}/test", action(scope, receivers.test)),
                ("POST", "/quick", action(scope, quick.subscribe)),
                ("POST", "/hint", action(scope, quick.hint)),
                ("POST", "/tasks", action(scope, pages.section(pages.switches))),
                ("POST", "/servers", action(scope, pages.section(pages.alerts))),
            ]
            abo_routes = pages.abo_pages.routes(pages.note, pages.overview)
            routes += [("POST", s, action(scope, b)) for s, b in abo_routes]
        for method, suffix, endpoint in routes:
            router.add_api_route(
                scope + suffix,
                endpoint,
                methods=[method],
                response_class=HTMLResponse,
                include_in_schema=False,
            )

    # -- Glocke -----------------------------------------------------------------------------

    toggle = bell_toggle(
        pages.settings,
        pages.subscriptions,
        pages.user_receivers,
        home=SELF,
        note=pages.note,
        after_change=pages.after_change,
        redirect=ctx.redirect,
    )
    router.add_api_route(
        f"{SELF}/bell",
        action(SELF, toggle),
        methods=["POST"],
        response_class=HTMLResponse,
        include_in_schema=False,
    )
    return router
