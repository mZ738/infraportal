"""Kurze Auswahl zum Abonnieren und Ausblenden des Hinweises (``notifications/quickchoice.py``).

Beide Formulare stehen auf der Startseite einer Anwendung und im Reiter „Was bekomme ich?“;
``back`` sagt, wohin es danach zurückgeht. ``subscriptions.py`` trägt die Routen ein.
"""

from __future__ import annotations

from collections.abc import Callable

from fastapi import Request
from fastapi.responses import Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from ...fielderrors import FormError
from ...repository import Session
from ..areas import AREAS
from ..pages import Owner, safe_back
from ..quickchoice import NO_AREA, SUBSCRIBED, HiddenHints, quick_choice, quick_inputs
from ..store import Subscription, SubscriptionError, SubscriptionInput
from .owner import OwnerPages


def _same(item: Subscription, data: SubscriptionInput, receiver_id: int) -> bool:
    return (
        item.user_receiver_id == receiver_id
        and (item.area, item.mode, item.min_severity) == (data.area, data.mode, data.min_severity)
        and item.team.casefold() == data.team.casefold()
        and not item.objects
        and not item.tenants
    )


class QuickPages:
    def __init__(self, pages: OwnerPages, form: Callable[..., Response]) -> None:
        self.pages = pages
        self.form = form
        """Das volle Formular (``SubscriptionPages.page``), wenn die Eingabe nicht geht."""
        self.hidden = HiddenHints(pages.ctx.database)

    def subscribe(
        self, request: Request, session: Session, owner: Owner, fields: dict[str, str], _: list[str]
    ) -> Response:
        """Legt je Bereich und Team ein Abonnement an; ein gleiches gibt es danach nur einmal."""
        pages = self.pages
        app_id = fields.get("app", "")
        reception = pages.reception(owner)
        areas = reception.areas(app_id)
        if not areas:
            raise StarletteHTTPException(status_code=404)
        back = safe_back(fields.get("back", ""), "")
        choice = quick_choice(reception, app_id, areas)
        if choice.receiver is None:
            tab = "ziele" if choice.has_receiver else "ziel-neu"
            return pages.go(owner, "notif_need_receiver", tab=tab)
        wanted = quick_inputs(choice, fields)
        if not wanted:
            if back:
                return pages.ctx.redirect(f"{back}?abo={NO_AREA}")
            return pages.go(owner, "notif_quick_area", tab=f"app-{app_id}")
        for data in wanted:
            same = next(
                (s for s in reception.subscriptions if _same(s, data, choice.receiver.id)), None
            )
            if same is not None and same.enabled:
                continue
            try:
                if same is not None:
                    pages.subscriptions.set_enabled(same.id, True)
                else:
                    pages.subscriptions.add(
                        data,
                        created_by=session.user.username,
                        user_id=owner.user_id,
                        user_receiver_id=choice.receiver.id,
                    )
            except SubscriptionError as exc:
                pages.after_change()
                return self._rejected(request, session, owner, data, choice.receiver.id, exc)
            target = AREAS[data.area].title + (f" ({data.team})" if data.team else "")
            pages.note(request, session, owner, "abonnieren", target)
        pages.after_change()
        if back:
            return pages.ctx.redirect(f"{back}?abo={SUBSCRIBED}")
        return pages.go(owner, "notif_sub_added", tab=f"app-{app_id}")

    def _rejected(
        self,
        request: Request,
        session: Session,
        owner: Owner,
        data: SubscriptionInput,
        receiver_id: int,
        exc: SubscriptionError,
    ) -> Response:
        """Das volle Formular mit den Werten der Auswahl und der Meldung."""
        values = {
            "area": data.area,
            "mode": data.mode,
            "min_severity": data.min_severity,
            "tenants": "",
            "team": data.team,
            "enabled": "1",
            "receiver": str(receiver_id),
        }
        return self.form(
            request,
            session,
            owner,
            area_key=data.area,
            item=None,
            values=values,
            chosen=set(),
            error=FormError.one(exc.field, str(exc)),
            status_code=400,
        )

    def hint(
        self, request: Request, session: Session, owner: Owner, fields: dict[str, str], _: list[str]
    ) -> Response:
        """Hinweis einer Anwendung ausblenden oder (``show=1``) wieder zeigen."""
        pages = self.pages
        app_id = fields.get("app", "")
        if not pages.reception(owner).areas(app_id):
            raise StarletteHTTPException(status_code=404)
        show = fields.get("show") == "1"
        self.hidden.set(owner.user_id, app_id, not show)  # type: ignore[arg-type]
        title = next(app.title for app in pages.settings.apps if app.id == app_id)
        what = "Hinweis wieder zeigen" if show else "Hinweis ausblenden"
        pages.note(request, session, owner, what, title)
        back = safe_back(fields.get("back", ""), "")
        if back:
            return pages.ctx.redirect(back)
        return pages.go(owner, "notif_hint_shown", tab=f"app-{app_id}")
