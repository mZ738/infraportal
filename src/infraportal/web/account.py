"""Info, Änderungen und das eigene Konto."""

from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, HTMLResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from .. import __version__
from ..appearance import ACCENTS, HOME_STYLES, MOTIONS
from ..backgrounds import BACKGROUND_THEMES, USER_CHOICES
from ..build_info import handbook_path
from ..changelog import load as load_changelog
from ..fielderrors import FormError
from ..info import HANDBOOK_URL, collect_info
from ..integrations.azuredevops.client import is_qualified
from ..notices import load as load_notices
from ..repository import ROLE_TITLES, THEMES, Repository, Session
from ..security import MIN_PASSWORD_LENGTH, PasswordPolicyError
from .common import _client_ip, logger, session_cookie_name
from .context import PortalContext
from .home_layout import DAY_CHOICES, WIDTHS
from .home_widgets import HomeWidgets
from .setup_steps import entry as setup_entry
from .start_page import MAX_START_PAGE, start_choices, start_selection, start_title
from .team_requests import TeamRequestPages


def design_context(ctx: PortalContext) -> dict[str, object]:
    """Was die Auswahl der Darstellung braucht (``_design_fields.html``): im Konto und im
    Einrichtungs-Dialog."""
    with_image = ctx.backgrounds.themes()
    return {
        "themes": THEMES,
        "home_styles": HOME_STYLES,
        "accents": ACCENTS,
        "motions": MOTIONS,
        "background_choices": USER_CHOICES,
        "background_keys": with_image,
        "background_themes": [BACKGROUND_THEMES[t] for t in with_image.split()],
    }


def save_design(repository: Repository, username: str, form: dict[str, str]) -> str:
    """Darstellung des Kontos aus dem Formular: ``theme`` ist Pflicht, ``background``,
    ``home_style``, ``accent`` und ``motion`` bleiben unverändert, wenn sie fehlen. Liefert die
    gewählten Werte als Text für das Protokoll; leer, wenn eine Wahl nicht zur Auswahl gehört:
    Dann ändert sich nichts. Der eine Weg für „Konto“ und für den Einrichtungs-Dialog."""
    theme = str(form.get("theme", ""))
    optional = (
        ("Stil", form.get("home_style"), HOME_STYLES),
        ("Akzent", form.get("accent"), ACCENTS),
        ("Bewegung", form.get("motion"), MOTIONS),
        ("Bild", form.get("background"), USER_CHOICES),
    )
    if theme not in THEMES or any(v is not None and v not in names for _, v, names in optional):
        return ""
    style, accent, motion, background = (value for _, value, _ in optional)
    repository.set_theme(username, theme)
    if background is not None:
        repository.set_background(username, background)
    repository.set_appearance(username, home_style=style, accent=accent, motion=motion)
    chosen = [f"Design={THEMES[theme]}"]
    chosen += [f"{label}={names[v]}" for label, v, names in optional if v is not None]
    return ", ".join(chosen)


def create_router(ctx: PortalContext, home_widgets: HomeWidgets) -> APIRouter:
    router = APIRouter()
    settings = ctx.settings
    session_cookie = session_cookie_name(settings.cookie_secure)
    database = ctx.database
    repository = ctx.repository
    audit = ctx.audit
    started_at = ctx.started_at
    login_throttle = ctx.login_throttle
    ip_throttle = ctx.ip_throttle
    password_checks = ctx.password_checks
    current_session = ctx.current_session
    render = ctx.render
    read_form = ctx.read_form
    redirect = ctx.redirect
    login_redirect = ctx.login_redirect
    set_cookie = ctx.set_cookie
    origin = ctx.origin
    team_pages = TeamRequestPages(ctx)

    # --- Info und Konto --------------------------------------------------------------------

    @router.get("/info", response_class=HTMLResponse)
    def info_page(request: Request) -> Response:
        session = current_session(request)
        if session is None:
            return login_redirect("/info")
        info = collect_info(settings, database, started_at)
        return render(request, "info.html", session, active="info", info=info)

    @router.get(HANDBOOK_URL)
    def handbook(request: Request) -> Response:
        """Das Betriebshandbuch dieser Version (seit 3.58.0), nur angemeldet."""
        session = current_session(request)
        if session is None:
            return login_redirect("/info")
        path = handbook_path()
        if path is None:
            raise StarletteHTTPException(status_code=404)
        return FileResponse(
            path,
            media_type="application/pdf",
            filename=f"Betriebshandbuch-{__version__}.pdf",
            content_disposition_type="inline",
        )

    @router.get("/info/licenses", response_class=HTMLResponse)
    def notices_page(request: Request) -> Response:
        """Lizenz des Portals, Softwareliste und fremde Bestandteile.

        Offen wie die Anmeldeseite, die sie verlinkt. Versionen stehen dort nur angemeldet oder
        mit LOGIN_SHOW_VERSION.
        """
        session = current_session(request)
        versions = session is not None or settings.login_show_version
        return render(
            request,
            "notices.html",
            session,
            active="info",
            notices=load_notices(versions=versions),
            versions=versions,
        )

    @router.get("/about", response_class=HTMLResponse)
    def about_page(request: Request) -> Response:
        # Offen wie die Anmeldeseite (seit 3.1.0): Sie zeigt nur, was ein Admin eigens dafür
        # hinterlegt hat, und die Version nur angemeldet oder mit LOGIN_SHOW_VERSION.
        return render(request, "about.html", current_session(request), active="about")

    @router.get("/info/changes", response_class=HTMLResponse)
    def changelog_page(request: Request) -> Response:
        session = current_session(request)
        if session is None:
            return login_redirect("/info/changes")
        _, releases = load_changelog()
        return render(
            request,
            "changelog.html",
            session,
            active="info",
            releases=releases,
            current=__version__,
        )

    def account_page(
        request: Request,
        session: Session,
        *,
        error: ValueError | str | None = None,
        status_code: int = 200,
    ) -> Response:
        return render(
            request,
            "account.html",
            session,
            active="account",
            role_title=ROLE_TITLES[session.user.role],
            must_change_password=session.user.must_change_password and not session.via_ad,
            via_ad=session.via_ad,
            sessions=repository.list_sessions(
                session.user.username, current_token=request.cookies.get(session_cookie)
            ),
            error=error,
            **design_context(ctx),
            min_password_length=MIN_PASSWORD_LENGTH,
            devops_enabled=ctx.devops_account is not None,
            devops=ctx.devops_account(session.user.id) if ctx.devops_account else None,
            azdo_name=(azdo_name := repository.azdo_name_of(session.user.username)),
            azdo_qualified=is_qualified(azdo_name),
            start_groups=start_choices(session.user, settings.apps),
            start_page=repository.start_page_of(session.user.username),
            home_order=home_widgets.order(session.user),
            home_widths=WIDTHS,
            home_days=DAY_CHOICES,
            **team_pages.context(session.user),
            status_code=status_code,
        )

    @router.get("/account", response_class=HTMLResponse)
    def account(request: Request) -> Response:
        session = current_session(request)
        if session is None:
            return login_redirect("/account")
        return account_page(request, session)

    @router.post("/account/password", response_class=HTMLResponse)
    async def account_password(request: Request) -> Response:
        session = await run_in_threadpool(current_session, request)
        if session is None:
            return login_redirect("/account")
        form = await read_form(request, session.csrf_token)
        username = session.user.username
        new_password = form.get("new", "")
        if new_password != form.get("repeat", ""):
            return await run_in_threadpool(
                account_page,
                request,
                session,
                error=FormError.one("repeat", "Die neuen Passwörter stimmen nicht überein."),
                status_code=400,
            )
        if form.get("current", "") == new_password:
            return await run_in_threadpool(
                account_page,
                request,
                session,
                error=FormError.one(
                    "new", "Das neue Passwort muss sich vom aktuellen unterscheiden."
                ),
                status_code=400,
            )
        # Dieselbe Drosselung wie bei der Anmeldung: Eine offene Sitzung darf das Passwort nicht
        # beliebig oft durchprobieren.
        ip = _client_ip(request)
        key = f"{ip}|{username.lower()}"
        if not ip_throttle.try_acquire(ip):
            allowed = False
        elif not login_throttle.try_acquire(key):
            ip_throttle.release(ip)
            allowed = False
        else:
            allowed = True
        if not allowed:
            logger.warning("Passwortänderung gedrosselt für %s (Benutzer %r)", ip, username)
            return await run_in_threadpool(
                account_page,
                request,
                session,
                error="Zu viele Fehlversuche. Bitte später erneut versuchen.",
                status_code=429,
            )
        async with password_checks:
            user = await run_in_threadpool(
                repository.authenticate, username, form.get("current", "")
            )
        if user is None:
            logger.warning("Passwortänderung abgelehnt für %r von %s", username, ip)
            await run_in_threadpool(
                audit.record, username, ip, "Passwort ändern", outcome="abgelehnt"
            )
            return await run_in_threadpool(
                account_page,
                request,
                session,
                error=FormError.one("current", "Das aktuelle Passwort ist falsch."),
                status_code=400,
            )
        login_throttle.reset(key)
        ip_throttle.release(ip)

        def change() -> str:
            # Beendet alle Sitzungen dieses Kontos, auch die laufende; sie bekommt eine neue.
            repository.set_password(username, new_password)
            token, _ = repository.create_session(
                user, timedelta(hours=settings.session_ttl_hours), **origin(request)
            )
            return token

        try:
            async with password_checks:
                token = await run_in_threadpool(change)
        except PasswordPolicyError as exc:
            return await run_in_threadpool(
                account_page,
                request,
                session,
                error=FormError.one("new", f"{exc}."),
                status_code=400,
            )
        logger.info("Passwort geändert: %s von %s", username, ip)
        await run_in_threadpool(audit.record, username, ip, "Passwort ändern")
        target = "/account?msg=password_changed"
        if session.user.must_change_password and not session.via_ad:
            # Die verlangte Änderung ist erledigt: Jetzt erst folgt der Einrichtungs-Dialog
            # (seit 4.10.0), den die Anmeldung dafür zurückgestellt hat.
            wizard = await run_in_threadpool(setup_entry, ctx, user, None, "password_changed")
            target = wizard or target
        response = redirect(target)
        set_cookie(response, session_cookie, token, max_age=settings.session_ttl_hours * 3600)
        return response

    @router.post("/account/theme", response_class=HTMLResponse)
    async def account_theme(request: Request) -> Response:
        """Darstellung des eigenen Kontos; darf auch, wer nur lesen darf. Design seit 3.16.0,
        Hintergrundbild seit 3.53.0, seit 4.10.0 dazu Stil der Startseite, Akzentfarbe und
        Bewegung (appearance.py). Pflicht ist nur das Design; fehlt eines der übrigen Felder,
        bleibt dort die bisherige Wahl. Angenommen werden nur die Kennungen der Auswahl."""
        session = await run_in_threadpool(current_session, request)
        if session is None:
            return login_redirect("/account")
        form = await read_form(request, session.csrf_token)
        username = session.user.username
        chosen = await run_in_threadpool(save_design, repository, username, form)
        if not chosen:
            raise StarletteHTTPException(status_code=400)
        await run_in_threadpool(
            audit.record,
            username,
            _client_ip(request),
            "Eigene Darstellung setzen",
            target=f"{username}: {chosen}",
        )
        return redirect("/account?msg=theme_saved#darstellung")

    @router.post("/account/start-page", response_class=HTMLResponse)
    async def account_start_page(request: Request) -> Response:
        """Standardseite des eigenen Kontos (seit 4.7.0); darf auch, wer nur lesen darf.
        Zwei Felder: Anwendung und Unterseite. Angenommen wird nur ein Paar aus der Auswahl
        dieses Benutzers (start_page.py); beide leer heißt Startseite."""
        session = await run_in_threadpool(current_session, request)
        if session is None:
            return login_redirect("/account")
        form = await read_form(request, session.csrf_token)
        app = str(form.get("start_app", ""))[: MAX_START_PAGE + 1]
        page = str(form.get("start_sub", ""))[: MAX_START_PAGE + 1]
        user = session.user

        def save() -> str:
            path, problem = start_selection(user, settings.apps, app, page)
            title = None if problem else start_title(user, settings.apps, path)
            if problem or title is None:
                return problem or "start_page_invalid"
            repository.set_start_page(user.username, path)
            audit.record(
                user.username,
                _client_ip(request),
                "Eigene Standardseite setzen",
                target=f"{user.username}: {title}",
            )
            return "start_page_saved" if path else "start_page_removed"

        return redirect(f"/account?msg={await run_in_threadpool(save)}#start")

    @router.post("/account/sessions/end", response_class=HTMLResponse)
    async def account_sessions_end(request: Request) -> Response:
        """Eigene andere Sitzungen beenden; die laufende bleibt (dafür gibt es Abmelden)."""
        session = await run_in_threadpool(current_session, request)
        if session is None:
            return login_redirect("/account")
        form = await read_form(request, session.csrf_token)
        raw = str(form.get("session", ""))
        session_id = int(raw) if raw.isascii() and raw.isdigit() and len(raw) < 10 else None
        ended = await run_in_threadpool(
            lambda: repository.end_sessions(
                session.user.username,
                session_id=session_id,
                keep_token=request.cookies.get(session_cookie),
            )
        )
        await run_in_threadpool(
            audit.record,
            session.user.username,
            _client_ip(request),
            "Sitzungen beenden",
            target=f"{session.user.username}: {ended}",
        )
        return redirect("/account?msg=sessions_ended#sitzungen")

    return router
