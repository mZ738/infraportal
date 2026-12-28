"""Die Startseite des Portals (``/``) und die Verwaltung ihrer Bausteine im Konto.

Seit 4.10.0 steht über den Kacheln der Anwendungen der Block „Für mich“
(``home_widgets.py``). Welche Bausteine dort stehen, ordnet jeder unter Konto → Startseite:
jeder Knopf ein kleines Formular, ohne JavaScript. Die Seite liegt hier und nicht in
``web/app.py``, das an der Obergrenze von 600 Zeilen ist.

Die Anordnung ist eine Einstellung der Darstellung wie das Design: Sie steht nicht im
Änderungsprotokoll.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from ..repository import User
from .calendar_sources import CalendarSources
from .context import PortalContext
from .home_layout import DAY_CHOICES, WIDTHS, UnknownWidgetError
from .home_widgets import HomeWidgets

ACTIONS = ("hoch", "runter", "optionen", "entfernen", "hinzufuegen", "vorgabe")
"""Letzter Teil der Adresse ``/account/startseite/<aktion>``."""
ANCHOR = "baustein-"
"""Sprungmarke eines Bausteins in der Liste im Konto: Dort steht man nach „Hoch“ wieder."""
ORDER_ANCHOR = "bausteine"
_DAYS = {str(choice): choice for choice in DAY_CHOICES}


@dataclass(frozen=True)
class HomePage:
    router: APIRouter
    widgets: HomeWidgets


def create(ctx: PortalContext, pat_notice: Callable[[int], str]) -> HomePage:
    router = APIRouter()
    widgets = HomeWidgets(
        ctx.database,
        ctx.settings,
        CalendarSources(ctx.database, ctx.settings, ctx.certificate_repository),
    )

    @router.get("/", response_class=HTMLResponse)
    def home(request: Request) -> Response:
        session = ctx.current_session(request)
        if session is None:
            return ctx.login_redirect(None)
        return ctx.render(
            request,
            "home.html",
            session,
            active="home",
            pat_notice=pat_notice(session.user.id),
            home_widgets=widgets.views(session.user),
            home_any=bool(widgets.allowed(session.user)),
        )

    def change(user: User, action: str, key: str, form: dict[str, str]) -> str:
        """Führt eine Aktion aus; liefert Meldung und Sprungmarke für die Weiterleitung."""
        layout = widgets.layout
        if action == "vorgabe":
            layout.reset(user.id)
            return f"home_reset#{ORDER_ANCHOR}"
        allowed = widgets.allowed(user)
        widget = allowed.get(key)
        if widget is None:
            return f"home_invalid#{ORDER_ANCHOR}"
        try:
            if action in ("hoch", "runter"):
                layout.move(user.id, key, allowed, up=action == "hoch")
            elif action == "entfernen":
                layout.remove(user.id, key, allowed)
                return f"home_removed#{ORDER_ANCHOR}"
            elif action == "hinzufuegen":
                layout.add(user.id, key, allowed)
            else:
                width = form.get("width", "")
                raw = form.get("days", "")
                if width not in WIDTHS or (raw and raw not in _DAYS):
                    return f"home_invalid#{ANCHOR}{key}"
                days = _DAYS.get(raw) if widget.has_days else None
                layout.set_options(user.id, key, allowed, width=width, days=days)
        except UnknownWidgetError:
            return f"home_invalid#{ORDER_ANCHOR}"
        return f"home_saved#{ANCHOR}{key}"

    @router.post("/account/startseite/{action}", response_class=HTMLResponse)
    async def home_widgets_change(request: Request, action: str) -> Response:
        """Bausteine der eigenen Startseite ordnen; darf auch, wer nur lesen darf. Angenommen
        wird nur ein Baustein, den dieser Benutzer jetzt haben darf."""
        session = await run_in_threadpool(ctx.current_session, request)
        if session is None:
            return ctx.login_redirect("/account")
        # Erst das Token, dann die Adresse: Auch eine unbekannte Aktion weist ohne Token ab.
        form = await ctx.read_form(request, session.csrf_token)
        if action not in ACTIONS:
            raise StarletteHTTPException(status_code=404)
        key = str(form.get("widget", ""))[:40]
        target = await run_in_threadpool(change, session.user, action, key, form)
        return ctx.redirect(f"/account?msg={target}")

    return HomePage(router, widgets)
