"""Einrichtungs-Dialog nach der Anmeldung (seit 4.10.0): die Seiten unter ``/account/setup``.

Eine eigene Seite je Schritt, ohne Portalleiste (``account_setup.html``): Begrüßung mit dem,
was das Konto darf, Sachgebiet anfragen, Design, Benachrichtigungsziel für die Anwendung
Aufgaben, eigenes Zugriffstoken für Azure DevOps. Welche Schritte ein Lauf hat und wann er
beginnt, steht in ``setup_steps.py``; was schon gezeigt wurde, in ``setupsteps.py``.

Jeder Schritt lässt sich mit „Später“ übergehen: Das ist ein Link zum nächsten Schritt, es
ändert nichts. Gespeichert wird über dieselben Funktionen wie unter „Konto“, mit denselben
Prüfungen und denselben Einträgen im Änderungsprotokoll:

- Sachgebiet: ``team_requests.TeamRequestPages.submit``
- Design: ``account.save_design``
- Ziel: ``notifications.web.receivers.add_receiver``; das neue Ziel wird Standardziel, wenn das
  Konto danach noch keins hat, das eingeschaltet ist
- Token: ``account_devops.save_token``, mit derselben Drossel wie „Konto“ (deshalb hängt
  :func:`install` beide Router ein)

Wer die Seiten verlässt, wird nicht zurückgeholt; die Sperren der Anwendungen (Aufgaben erst mit
Ziel, Ticket erst mit Token) bleiben, wie sie sind.
"""

from __future__ import annotations

from urllib.parse import urlsplit

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import HTMLResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from ..devopsaccounts import DevopsAccounts
from ..fielderrors import FormError
from ..integrations.azuredevops.client import WorkItemClient
from ..monitoring.receivers import KIND_EMAIL, KIND_TITLES, ReceiverError
from ..notifications.pages import safe_receiver_values
from ..notifications.web.common import SELF
from ..notifications.web.owner import OwnerPages
from ..notifications.web.receivers import add_receiver
from ..repository import ROLE_TITLES, Session, User
from ..security import LoginThrottle
from ..setupsteps import DESIGN, TARGET, TEAM, TOKEN, WELCOME, SetupSteps
from ..team_term import Titles, fill
from . import account_devops
from .account import design_context, save_design
from .apps import Apps
from .common import _FLASH_MESSAGES, safe_next_path
from .context import PortalContext
from .notification_routes import notifications_context
from .setup_steps import BASE, restart, step_url, target_applies, token_applies
from .start_page import start_target
from .team_requests import MESSAGES as TEAM_MESSAGES
from .team_requests import TeamRequestPages

TITLES = Titles(
    {
        WELCOME: "Willkommen",
        TEAM: "{TERM.one}",
        DESIGN: "Design",
        TARGET: "Benachrichtigungen",
        TOKEN: "Azure DevOps",
    }
)
"""Kurzname je Schritt für die Fortschrittsanzeige."""


def install(
    app: FastAPI,
    ctx: PortalContext,
    apps: Apps,
    accounts: DevopsAccounts,
    work_items: WorkItemClient | None,
) -> None:
    """Hängt „Konto → Azure DevOps“ und den Einrichtungs-Dialog ein. Beide prüfen ein neues
    Zugriffstoken über dieselbe Drossel: Fünf Versuche gelten je Person, nicht je Seite."""
    throttle = account_devops.token_throttle()
    app.include_router(account_devops.create_router(ctx, accounts, work_items, throttle))
    app.include_router(create_router(ctx, apps, accounts, work_items, throttle))


def create_router(
    ctx: PortalContext,
    apps: Apps,
    accounts: DevopsAccounts,
    work_items: WorkItemClient | None,
    throttle: LoginThrottle,
) -> APIRouter:
    router = APIRouter()
    settings = ctx.settings
    store = SetupSteps(ctx.database)
    teams = TeamRequestPages(ctx)
    # Die eigenen Ziele gibt es nur mit der Anwendung Monitoring (wie /account/notifications).
    targets = (
        OwnerPages(notifications_context(ctx), apps.monitoring, apps.tasks)
        if apps.monitoring is not None
        else None
    )

    def after(user: User, raw_next: str | None) -> str:
        """Wohin es nach dem letzten Schritt geht: das Ziel der Anmeldung, sonst die
        Standardseite des Kontos, sonst die Startseite."""
        target = safe_next_path(raw_next)
        if target and not target.startswith(BASE):
            app_id = ctx.app_of(urlsplit(target).path)
            if app_id is None or user.can_use(app_id):
                return target
        stored = ctx.repository.start_page_of(user.username)
        return start_target(user, settings.apps, stored) or "/"

    def forward(user: User, run: tuple[str, ...], step: str, raw_next: str | None, msg: str) -> str:
        """Adresse nach einem gespeicherten Schritt; die Meldung steht auf der nächsten Seite."""
        index = run.index(step)
        if index + 1 < len(run):
            return step_url(run[index + 1], safe_next_path(raw_next), msg)
        target = after(user, raw_next)
        if "?" in target or "#" in target or ctx.app_of(target) is not None:
            return target  # Seiten der Anwendungen kennen die Meldungen des Portals nicht
        return f"{target}?msg={msg}"

    def page(
        request: Request,
        session: Session,
        step: str,
        raw_next: str | None,
        *,
        error: FormError | None = None,
        values: dict[str, str] | None = None,
        status_code: int = 200,
    ) -> Response:
        user = session.user
        run = store.run(user.id)
        if step not in run:
            # Kein Lauf oder ein Schritt, der nicht dazugehört: an den Anfang, sonst ins Konto.
            return ctx.redirect(step_url(run[0], safe_next_path(raw_next)) if run else "/account")
        store.mark_shown(user.id, step)
        index = run.index(step)
        next_path = safe_next_path(raw_next)
        last = index + 1 == len(run)
        context: dict[str, object] = {}
        if step == WELCOME:
            context = {
                "role_title": ROLE_TITLES[user.role],
                "role_titles": ROLE_TITLES,
                "member_teams": ctx.repository.member_teams(user.id),
            }
        elif step == TEAM:
            context = teams.context(user)
        elif step == DESIGN:
            context = design_context(ctx)
        elif step == TARGET:
            default = targets.user_receivers.default_for(user.id) if targets else None
            context = {
                "default_receiver": default,
                "receiver": None,
                "kind_titles": KIND_TITLES,
                "values": values or {"name": "", "kind": KIND_EMAIL, "address": "", "enabled": "1"},
            }
        elif step == TOKEN:
            context = {
                "devops": ctx.devops_account(user.id) if ctx.devops_account else None,
                "azdo_name": ctx.repository.azdo_name_of(user.username),
                "values": values or {"expires_on": ""},
            }
        return ctx.render(
            request,
            "account_setup.html",
            session,
            step=step,
            steps=[
                {
                    "key": key,
                    "title": TITLES[key],
                    "url": step_url(key, next_path),
                    "state": "current" if key == step else "done" if at < index else "todo",
                }
                for at, key in enumerate(run)
            ],
            number=index + 1,
            total=len(run),
            title=TITLES[step],
            last=last,
            back_url=step_url(run[index - 1], next_path) if index else "",
            forward_url=after(user, raw_next) if last else step_url(run[index + 1], next_path),
            next_path=next_path or "",
            error=error,
            status_code=status_code,
            **context,
        )

    @router.get(BASE, response_class=HTMLResponse)
    def setup_start(request: Request) -> Response:
        """Einstieg ohne Schritt: der erste des jüngsten Laufs; ohne Lauf das Konto."""
        session = ctx.current_session(request)
        if session is None:
            return ctx.login_redirect(BASE)
        run = store.run(session.user.id)
        raw_next = safe_next_path(request.query_params.get("next"))
        return ctx.redirect(step_url(run[0], raw_next) if run else "/account")

    @router.get(BASE + "/{step}", response_class=HTMLResponse)
    def setup_step(request: Request, step: str) -> Response:
        session = ctx.current_session(request)
        if session is None:
            return ctx.login_redirect(BASE)
        return page(request, session, step, request.query_params.get("next"))

    @router.post(BASE + "/restart", response_class=HTMLResponse)
    async def setup_restart(request: Request) -> Response:
        """„Einrichtung erneut starten“ im Konto: alle Schritte, die das Konto betreffen."""
        session = await run_in_threadpool(ctx.current_session, request)
        if session is None:
            return ctx.login_redirect("/account")
        await ctx.read_form(request, session.csrf_token)
        return ctx.redirect(await run_in_threadpool(restart, ctx, session.user))

    @router.post(BASE + "/team", response_class=HTMLResponse)
    async def setup_team(request: Request) -> Response:
        """Stellt die Anfrage wie Konto → Team; über sie entscheiden andere, der Dialog
        geht gleich weiter."""
        session = await run_in_threadpool(ctx.current_session, request)
        if session is None:
            return ctx.login_redirect(BASE)
        form = await ctx.read_form(request, session.csrf_token)
        user = session.user

        def handle() -> Response:
            run = store.run(user.id)
            if TEAM not in run:
                raise StarletteHTTPException(status_code=404)
            key = teams.submit(request, user, form.get("team", ""))
            if key == "team_request_invalid":
                return page(
                    request,
                    session,
                    TEAM,
                    form.get("next"),
                    error=FormError.one("team", fill(TEAM_MESSAGES[key][1])),
                    status_code=400,
                )
            return ctx.redirect(forward(user, run, TEAM, form.get("next"), key))

        return await run_in_threadpool(handle)

    @router.post(BASE + "/design", response_class=HTMLResponse)
    async def setup_design(request: Request) -> Response:
        session = await run_in_threadpool(ctx.current_session, request)
        if session is None:
            return ctx.login_redirect(BASE)
        form = await ctx.read_form(request, session.csrf_token)
        user = session.user

        def handle() -> Response:
            run = store.run(user.id)
            if DESIGN not in run:
                raise StarletteHTTPException(status_code=404)
            if not save_design(ctx.repository, user.username, form):
                raise StarletteHTTPException(status_code=400)
            return ctx.redirect(forward(user, run, DESIGN, form.get("next"), "theme_saved"))

        return await run_in_threadpool(handle)

    @router.post(BASE + "/target", response_class=HTMLResponse)
    async def setup_target(request: Request) -> Response:
        """Legt das Ziel an wie Mein Konto → Benachrichtigungen. Hat das Konto danach kein
        eingeschaltetes Standardziel, wird es das neue: Erst damit öffnet sich die Anwendung
        Aufgaben."""
        session = await run_in_threadpool(ctx.current_session, request)
        if session is None:
            return ctx.login_redirect(BASE)
        fields = await ctx.read_form(request, session.csrf_token, max_fields=12)
        user = session.user

        def handle() -> Response:
            run = store.run(user.id)
            if targets is None or TARGET not in run or not target_applies(ctx, user):
                raise StarletteHTTPException(status_code=404)
            owner = targets.owner_for(request, SELF, session)
            try:
                number = add_receiver(targets, request, session, owner, fields)
            except ReceiverError as exc:
                return page(
                    request,
                    session,
                    TARGET,
                    fields.get("next"),
                    error=FormError.one(exc.field, str(exc)),
                    values=safe_receiver_values(fields),
                    status_code=400,
                )
            receivers = targets.user_receivers
            if fields.get("enabled") == "1" and receivers.default_for(user.id) is None:
                receivers.set_default(user.id, number)
                name = " ".join(fields.get("name", "").split())
                targets.note(request, session, owner, "Standardziel wählen", name)
            return ctx.redirect(
                forward(user, run, TARGET, fields.get("next"), "notif_receiver_added")
            )

        return await run_in_threadpool(handle)

    @router.post(BASE + "/token", response_class=HTMLResponse)
    async def setup_token(request: Request) -> Response:
        """Prüft und speichert das Token wie „Konto → Azure DevOps“. Scheitert es, steht die
        Meldung am Feld; der Wert kommt nie zurück in die Seite."""
        session = await run_in_threadpool(ctx.current_session, request)
        if session is None:
            return ctx.login_redirect(BASE)
        form = await ctx.read_form(request, session.csrf_token)
        user = session.user

        def handle() -> Response:
            run = store.run(user.id)
            if work_items is None or TOKEN not in run or not token_applies(ctx, user):
                raise StarletteHTTPException(status_code=404)
            key = account_devops.save_token(
                ctx, accounts, work_items, throttle, request, user, form
            )
            if key != "devops_saved":
                return page(
                    request,
                    session,
                    TOKEN,
                    form.get("next"),
                    error=FormError.one(
                        "expires_on" if key == "devops_day" else "pat", _FLASH_MESSAGES[key][1]
                    ),
                    values={"expires_on": form.get("expires_on", "")[:10]},
                    status_code=429 if key == "devops_throttled" else 400,
                )
            return ctx.redirect(forward(user, run, TOKEN, form.get("next"), key))

        return await run_in_threadpool(handle)

    return router
