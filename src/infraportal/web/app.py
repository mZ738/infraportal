"""Die Anwendung des Portals: Dienste, Anwendungen einhängen, Middleware und die Router."""

from __future__ import annotations

import asyncio
import sqlite3
from datetime import timedelta
from urllib.parse import urlencode

from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from .. import __version__, fielderrors, people, team_term, teamgaps, teamscope
from ..adauth import AdLogin
from ..apitokens import ApiTokenStore
from ..audit import AuditLog
from ..backgrounds import BACKGROUND_THEMES, USER_BUNDLED, USER_NONE, BackgroundStore
from ..build_info import asset_version
from ..config import MONITORING_APP, AppConfig, Settings, group_apps
from ..db import Database, utc_now
from ..devopsaccounts import DevopsAccounts
from ..integrations.azuredevops.client import AzureDevOpsClient, WorkItemClient
from ..integrations.ldap.directory import SearchDirectory
from ..notifications.store import SubscriptionStore
from ..repository import Repository, Session, User
from ..runtime_settings import SettingsStore, key_env, list_lines, secret_box
from ..scope import NavApp, PortalNav
from ..security import AccountPace, LoginThrottle, OncePer, tokens_equal
from ..setup_code import code_path
from ..shared import keep
from ..suggestions import SuggestionStore
from ..systems.suggestion_field import SystemSuggestionField
from ..ui.kit import (
    BUSY_MESSAGE,
    PORTAL_CSP,
    PORTAL_SESSION_CSP,
    RETRY_AFTER_SECONDS,
    BusyDatabaseMiddleware,
    SecurityHeadersMiddleware,
    database_busy,
    flash_message,
)
from . import (
    account,
    admin_adperm,
    admin_apps,
    admin_audit,
    admin_permissions,
    admin_search,
    admin_settings,
    admin_team_defaults,
    admin_team_scope,
    admin_teams,
    admin_users,
    api_tokens,
    auth,
    auto_update,
    backgrounds_web,
    calendar_feed,
    home_page,
    news,
    refs,
    search,
    setup_wizard,
    suggestions,
    team_requests,
)
from .api_pages import install_api
from .app_mounts import mount_apps
from .apps import create_apps
from .common import (
    _FLASH_MESSAGES,
    _MAX_PARALLEL_PASSWORD_CHECKS,
    _PACKAGE_DIR,
    _STATIC_PATHS,
    _STATIC_PREFIX,
    SettingsHost,
    _client_ip,
    safe_next_path,
    session_cookie_name,
)
from .context import PortalContext
from .git_bridge import account_check
from .lifespan import make_lifespan
from .middleware import AccessGuard, PasswordChangeGate, TeamScopeGate
from .notification_routes import include_notifications
from .old_addresses import OldAddresses
from .sessions import create_sessions


def create_app(
    settings: Settings,
    *,
    start_scheduler: bool = True,
    work_items: WorkItemClient | None = None,
    host: SettingsHost | None = None,
    directory: SearchDirectory | None = None,
    ad_login: AdLogin | None = None,
) -> FastAPI:
    """``work_items`` ersetzt in Tests den Aufruf von Azure DevOps. Ohne ``host`` gibt es keine
    Seite Einstellungen."""
    team_term.configure(settings.team_term)
    database = Database(settings.database_path)
    # Seit 3.45.0: Automic-Läufe bekommen ihr Sachgebiet für den Filter nach diesen Regeln.
    teamscope.configure(automic_rules=settings.automic.team_rules)
    repository = Repository(database)
    audit = AuditLog(database, retention_days=settings.audit_retention_days)
    settings_store = SettingsStore(database)
    idle_limit = timedelta(minutes=settings.session_idle_minutes)
    setup_file = code_path(settings.database_path)
    started_at = utc_now()
    suggestion_store = SuggestionStore(
        database, settings.enabled_apps, system_field=SystemSuggestionField()
    )
    # Die Zähler überleben den Neuaufbau beim Speichern einer Einstellung (shared.keep): Bis
    # 2.9.0 begannen die Fehlversuche danach von vorn.
    kept = settings.database_path
    login_throttle = keep(
        kept, "throttle.login", lambda: LoginThrottle(max_failures=5, window_seconds=900)
    )
    # Fehlversuche mit dem AD-Konto zählen auch auf dessen Kontosperre im AD: früher bremsen.
    ad_throttle = keep(
        kept, "throttle.ad", lambda: LoginThrottle(max_failures=3, window_seconds=900)
    )
    if not settings.ad_login.enabled:
        ad_login = None
    elif ad_login is None:
        ad_login = AdLogin(settings.ad_login, settings.ad)
    ip_throttle = keep(
        kept, "throttle.ip", lambda: LoginThrottle(max_failures=30, window_seconds=900)
    )
    # Je lokalem Konto über alle Adressen, weich (keine Sperre).
    account_pace = keep(kept, "throttle.account", AccountPace)
    # Gedrosselte Versuche: ein Eintrag im Änderungsprotokoll je Adresse und 15 Minuten.
    throttle_notes = keep(kept, "throttle.notes", lambda: OncePer(window_seconds=900))
    # Jede Passwortprüfung belegt ~128 MiB (scrypt): gleichzeitige Prüfungen begrenzen. Gewartet
    # wird in der Event-Loop, nicht im Threadpool, damit andere Anfragen weiterlaufen.
    password_checks = asyncio.Semaphore(_MAX_PARALLEL_PASSWORD_CHECKS)

    # Eine Anbindung an Azure DevOps für alle Anwendungen.
    if work_items is None and settings.azure_devops is not None:
        work_items = AzureDevOpsClient(settings.azure_devops)

    # Seit 4.2.0: eigenes Zugriffstoken je Benutzer, verschlüsselt mit dem Schlüssel des Portals.
    devops_accounts = DevopsAccounts(
        database,
        lambda: secret_box(key_env(settings.database_path), settings_store),
        settings.azure_devops.url if settings.azure_devops is not None else "",
        settings.display_timezone,
    )
    apps = create_apps(
        settings,
        database,
        repository,
        audit,
        suggestion_store,
        work_items=work_items,
        devops_accounts=devops_accounts,
        directory=directory,
        ad_login=ad_login,
    )
    certificates_app = apps.certificates
    certificate_repository = apps.certificate_repository
    firewall_repository = apps.firewall_repository

    lifespan = make_lifespan(
        settings, database, repository, setup_file, apps, start_scheduler=start_scheduler
    )

    app = FastAPI(
        title=settings.title, lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None
    )
    app.state.certificates = certificates_app
    app.state.firewall = apps.firewall
    app.state.adperm = apps.adperm
    app.state.systems = apps.systems
    app.state.software = apps.software
    app.state.vulnerabilities = apps.vulnerabilities
    app.state.automic = apps.automic
    app.state.licenses = apps.licenses
    app.state.sap = apps.sap
    app.state.tickets = apps.tickets
    app.state.tasks = apps.tasks
    app.state.adwatch = apps.adwatch
    app.state.ticketboard = apps.ticketboard
    # Die Fußzeile verlinkt die offene Seite „Hinweise“ nur, wenn dort etwas hinterlegt ist.
    portal_about = bool(
        settings.environment_label or settings.login_contact or settings.login_notice
    )
    templates = Jinja2Templates(directory=_PACKAGE_DIR / "templates")
    # Ohne Einrückung der Block-Tags: Die Benutzerliste war sonst zu einem Viertel Leerraum.
    templates.env.trim_blocks = True
    templates.env.lstrip_blocks = True
    templates.env.filters["list_lines"] = list_lines
    fielderrors.install(templates.env)
    people.install(templates.env, database)
    templates.env.globals["TERM"] = team_term.TERM

    def team_gaps_total() -> int:
        """Zahl für „Sachgebiet fehlt“ in der Seitenleiste der Verwaltung (seit 3.45.0)."""
        monitor_views = None
        if certificates_app is not None and settings.certificates.monitoring.enabled:
            monitor_views = certificates_app.state.monitor.views
        sections = teamgaps.collect(database, settings, teamgaps.Sources(monitor_views))
        return sum(section.total for section in sections)

    templates.env.globals["team_gaps_total"] = team_gaps_total
    background_store = BackgroundStore(database)

    def background_of(user: User) -> str:
        """Wert von data-bg (seit 3.53.0): Designs mit Bild, leer, wer keins will. Wer das
        mitgelieferte Bild wählt, hat es in jedem Design (data-bg-src="bundled")."""
        if user.background == USER_NONE:
            return ""
        if user.background == USER_BUNDLED:
            return " ".join(BACKGROUND_THEMES)
        return background_store.themes()

    templates.env.globals["background_of"] = background_of
    # Einmal beim Start: Die Kennung liest _build.json und ändert sich im Betrieb nicht (bis
    # 3.70.x bei jeder Anfrage neu).
    assets = asset_version()
    templates.env.globals.update(
        portal_title=settings.title,
        static=_STATIC_PREFIX,
        apps=settings.apps,
        portal_version=__version__,
        login_show_version=settings.login_show_version,
        portal_environment=settings.environment_label,
        login_contact=settings.login_contact,
        login_notice=settings.login_notice,
        portal_about=portal_about,
        asset_version=assets,
        local_time=lambda value: value.astimezone(settings.display_timezone).strftime(
            "%d.%m.%Y %H:%M"
        ),
    )

    app.mount(_STATIC_PREFIX, StaticFiles(directory=_PACKAGE_DIR / "static"), name="static")

    sessions = create_sessions(settings, repository, audit, ad_login, idle_limit)
    local_first = sessions.local_first
    ad_sign_in = sessions.ad_sign_in
    origin = sessions.origin
    current_session = sessions.current_session

    def visible_apps(session: Session) -> tuple[AppConfig, ...]:
        return tuple(a for a in settings.apps if session.user.can_use(a.id))

    notifications_on = settings.is_enabled(MONITORING_APP)
    subscription_store = SubscriptionStore(database)

    def bell_state(session: Session) -> dict[str, object]:
        """Glocken der Seite (seit 3.44.0): eine Abfrage je Anfrage."""
        if not notifications_on:
            return {}
        items = [s for s in subscription_store.for_user(session.user.id) if s.enabled]
        plain = [s for s in items if not s.tenants and not s.team]
        single = {
            f"{s.area}:{s.objects[0][0]}:{s.objects[0][1]}" for s in plain if len(s.objects) == 1
        }
        covered = {
            f"{s.area}:{kind}:{key}" for s in plain if len(s.objects) > 1 for kind, key in s.objects
        }
        return {
            "notifications": "/account/notifications",
            "subscription_count": len(items),
            "bells": frozenset(single),
            "bell_covered": frozenset(covered - single),
            "bell_areas": frozenset(s.area for s in plain if not s.objects),
        }

    def nav_for(session: Session, app_id: str | None = None) -> PortalNav:
        user = session.user.within(app_id) if app_id else session.user
        return PortalNav(
            **bell_state(session),  # type: ignore[arg-type]
            home="/",
            logout="/logout",
            suggestions="/suggestions",
            api="/api",
            info="/info",
            account="/account",
            version=__version__,
            **session.user.look,
            background=background_of(session.user),
            background_source=session.user.background,
            admin="/admin/users" if session.user.is_admin else None,
            can_write=user.can_write,
            csrf_token=session.csrf_token,
            apps=tuple(
                NavApp(title=a.title, href=a.path + "/", id=a.id, group=a.group)
                for a in visible_apps(session)
            ),
            logo=f"{_STATIC_PREFIX}/favicon.svg",
            asset_version=assets,
            about="/about" if portal_about else None,
            environment=settings.environment_label,
            news_unread=news_unread(session.user),
            team_requests_open=team_pages.count(session.user),
            update_notice=update_notice(),
        )

    def set_cookie(response: Response, name: str, value: str, max_age: int) -> None:
        response.set_cookie(
            name,
            value,
            max_age=max_age,
            httponly=True,
            secure=settings.cookie_secure,
            samesite="lax" if name == session_cookie_name(settings.cookie_secure) else "strict",
            path="/",
        )

    def redirect(path: str) -> RedirectResponse:
        return RedirectResponse(path, status_code=303)

    def login_redirect(next_path: str | None) -> RedirectResponse:
        target = safe_next_path(next_path)
        if target and target != "/":
            return redirect("/login?" + urlencode({"next": target}))
        return redirect("/login")

    def render(
        request: Request,
        name: str,
        session: Session | None,
        *,
        status_code: int = 200,
        **context: object,
    ) -> Response:
        response = templates.TemplateResponse(
            request,
            name,
            {
                "user": session.user if session else None,
                "csrf_token": session.csrf_token if session else None,
                "flash": flash_message(_FLASH_MESSAGES, request.query_params.get("msg", "")),
                # Menü und Startseite zeigen nur die Anwendungen, die der Benutzer nutzen darf.
                "apps": visible_apps(session) if session else (),
                "app_groups": group_apps(visible_apps(session)) if session else (),
                # Dieselbe Leiste wie in den Anwendungen (_portalbar.html).
                "portal_nav": nav_for(session) if session else None,
                "team_notices": team_pages.notices(session),
                **context,
            },
            status_code=status_code,
        )
        if session is not None:
            # Nur nach der Anmeldung: eigene Skript-Dateien (Aufklappmenüs, Einklappen). Die
            # Middleware lässt einen schon gesetzten Kopf stehen.
            response.headers["Content-Security-Policy"] = PORTAL_SESSION_CSP
        return response

    def denied_page(request: Request, session: Session) -> Response:
        app_id = app_of(request.url.path)
        no_access = app_id is not None and not session.user.can_use(app_id)
        if no_access:
            # Eine eigene Seite statt der nackten Fehlermeldung: was fehlt und wer es freischaltet.
            title = next((a.title for a in settings.apps if a.id == app_id), "diese Anwendung")
            return render(request, "no_access.html", session, app_title=title, status_code=403)
        return render(
            request,
            "error.html",
            session,
            status=403,
            message="Dein Konto darf hier nur lesen.",
            status_code=403,
        )

    def app_of(path: str) -> str | None:
        """Die Anwendung, zu der ein Pfad gehört, sonst None."""
        for target in settings.apps:
            if path == target.path or path.startswith(target.path + "/"):
                return target.id
        return None

    # Reihenfolge: Was zuletzt hinzukommt, liegt außen. Die Sicherheits-Header gelten für alles.
    # Seit 3.45.0 innen: die Sachgebiets-Einschränkung für alles dahinter (teamscope.py).
    app.add_middleware(TeamScopeGate, current_session=current_session)
    app.add_middleware(
        AccessGuard,
        current_session=current_session,
        audit=audit,
        denied=denied_page,
        app_of=app_of,
    )
    app.add_middleware(PasswordChangeGate, current_session=current_session)
    app.add_middleware(BusyDatabaseMiddleware)
    app.add_middleware(OldAddresses)
    app.add_middleware(
        SecurityHeadersMiddleware,
        csp=PORTAL_CSP,
        static_prefixes=_STATIC_PATHS,
        hsts=settings.cookie_secure,
        cache_static=True,
    )

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException) -> Response:
        messages = {
            404: "Nicht gefunden",
            403: "Zugriff verweigert",
            405: "Methode nicht erlaubt",
            503: BUSY_MESSAGE,
        }
        # Im Threadpool: Die Seite baut die Leiste und liest dafür die Datenbank (bis 3.70.x im
        # Event-Loop).
        session = await run_in_threadpool(current_session, request)
        return await run_in_threadpool(
            render,
            request,
            "error.html",
            session,
            status=exc.status_code,
            message=messages.get(exc.status_code, "Fehler"),
            status_code=exc.status_code,
        )

    @app.exception_handler(OverflowError)
    async def number_too_large(request: Request, exc: OverflowError) -> Response:
        """Wie in den Anwendungen (ui.kit): eine Nummer, die SQLite nicht fasst, gibt es nicht."""
        return await http_error(request, StarletteHTTPException(status_code=404))

    @app.exception_handler(sqlite3.OperationalError)
    async def database_error(request: Request, exc: sqlite3.OperationalError) -> Response:
        """Wie in den Anwendungen (ui.kit): belegte Datenbank = 503 mit Retry-After.

        Die Seite kommt ohne Sitzung und ohne Leiste: Beides läse die Datenbank, die gerade
        belegt ist (bis 3.70.x wartete die Fehlerseite deshalb selbst noch einmal).
        """
        if not database_busy(exc):
            raise exc
        response = await run_in_threadpool(
            render, request, "error.html", None, status=503, message=BUSY_MESSAGE, status_code=503
        )
        response.headers["Retry-After"] = str(RETRY_AFTER_SECONDS)
        return response

    async def read_form(
        request: Request,
        expected_csrf: str | None,
        *,
        max_fields: int = 8,
        max_part_size: int = 4096,
    ) -> dict[str, str]:
        """Formular nach geprüftem CSRF-Token. Die Benutzerliste schickt bis zu 6 Felder
        (csrf_token, username, app oder password, role oder must_change, list_q, list_page);
        bis 1.43 lag die Grenze bei 5, „Rolle in Anwendung“ und „Passwort setzen“ scheiterten."""
        async with request.form(
            max_files=0, max_fields=max_fields, max_part_size=max_part_size
        ) as form:
            values = {key: value for key, value in form.items() if isinstance(value, str)}
        if not tokens_equal(values.get("csrf_token"), expected_csrf):
            raise StarletteHTTPException(status_code=403)
        return values

    # --- Portal ---------------------------------------------------------------------------

    @app.api_route(
        "/healthz",
        methods=["GET", "HEAD"],
        response_class=PlainTextResponse,
        include_in_schema=False,
    )
    def healthz() -> str:
        repository.count_users()
        return "ok"

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon() -> Response:
        # Seiten ohne eigenes <head> (etwa eine nackte Fehlerseite) lassen den Browser hier
        # fragen. Ein 404 stünde dann in der Konsole neben dem eigentlichen Fehler.
        return RedirectResponse(f"{_STATIC_PREFIX}/favicon.svg", status_code=308)

    def admin_session(request: Request) -> Session | None:
        """Die Sitzung eines Admins; ohne Anmeldung None, sonst abgewiesen und festgehalten."""
        session = current_session(request)
        if session is not None and not session.user.is_admin:
            audit.record(
                session.user.username,
                _client_ip(request),
                f"{request.method} {request.url.path}",
                outcome="abgewiesen",
            )
            raise StarletteHTTPException(status_code=403)
        return session

    # --- Seiten des Portals: je Bereich ein Modul --------------------------------------------

    ctx = PortalContext(
        settings=settings,
        host=host,
        database=database,
        repository=repository,
        audit=audit,
        settings_store=settings_store,
        backgrounds=background_store,
        suggestion_store=suggestion_store,
        certificate_repository=certificate_repository,
        firewall_repository=firewall_repository,
        setup_file=setup_file,
        started_at=started_at,
        ad_login=ad_login,
        login_throttle=login_throttle,
        ad_throttle=ad_throttle,
        ip_throttle=ip_throttle,
        account_pace=account_pace,
        throttle_notes=throttle_notes,
        password_checks=password_checks,
        certificates_app=certificates_app,
        firewall_app=apps.firewall,
        ad_app=apps.adperm,
        systems_app=apps.systems,
        software_app=apps.software,
        current_session=current_session,
        admin_session=admin_session,
        render=render,
        read_form=read_form,
        redirect=redirect,
        login_redirect=login_redirect,
        set_cookie=set_cookie,
        origin=origin,
        app_of=app_of,
        local_first=local_first,
        ad_sign_in=ad_sign_in,
        devops_account=devops_accounts.get if work_items is not None else None,
    )
    # Reihenfolge der Router = Reihenfolge der Routen, wie vor der Aufteilung (2.0.0).
    app.include_router(auth.create_router(ctx))
    # Seit 4.10.0: die Startseite mit ihren Bausteinen (home_page.py); das Konto ordnet sie.
    start = home_page.create(ctx, devops_accounts.notice)
    app.include_router(start.router)
    app.include_router(account.create_router(ctx, start.widgets))
    setup_wizard.install(app, ctx, apps, devops_accounts, work_items)
    # Seit 3.68.0: Kalender-Abos; ein AD-Konto wird beim Abruf wie beim Git-Token nachgeprüft.
    feed_account_ok = account_check(settings, ad_login, repository)
    app.include_router(calendar_feed.create_router(ctx, feed_account_ok))
    app.include_router(backgrounds_web.create_router(ctx))
    app.include_router(admin_users.create_router(ctx))
    app.include_router(admin_permissions.create_router(ctx))
    app.include_router(admin_audit.create_router(ctx))
    # Die Einstellungen zeigen auf ihrem Reiter die Seite der AD-Berechtigungen mit an.
    adperm_router, ad_admin_page = admin_adperm.create_router(ctx)
    app.include_router(admin_settings.create_router(ctx, ad_admin_page))
    app.include_router(admin_apps.create_router(ctx))
    app.include_router(admin_teams.create_router(ctx))
    app.include_router(admin_team_defaults.create_router(ctx))
    app.include_router(admin_team_scope.create_router(ctx))
    app.include_router(admin_search.create_router(ctx))
    app.include_router(search.create_router(ctx))
    app.include_router(refs.create_router(ctx))
    app.include_router(adperm_router)
    app.include_router(suggestions.create_router(ctx))
    news_unread = news.install(app, ctx)
    team_pages = team_requests.install(app, ctx)
    update_notice = auto_update.install(app, ctx)
    include_notifications(app, ctx, apps)

    # --- API für Skripte und Anwendungen ------------------------------------------------------

    # Seit 4.0.0: Tokens je Client, verschlüsselt mit dem Schlüssel des Portals (apitokens.py).
    api_token_store = ApiTokenStore(
        database, lambda: secret_box(key_env(settings.database_path), settings_store)
    )
    api_pages = install_api(
        app,
        settings,
        apps,
        suggestion_store,
        api_token_store,
        current_session=current_session,
        login_redirect=login_redirect,
        render=render,
    )
    monitoring_app = apps.monitoring
    app.include_router(
        api_tokens.create_router(
            ctx,
            api_token_store,
            api_pages.scopes,
            api_pages.token_page,
            changed=monitoring_app.state.service.sync if monitoring_app is not None else None,
        )
    )

    mount_apps(
        app,
        settings,
        apps,
        current_session=current_session,
        login_redirect=login_redirect,
        nav_for=nav_for,
        denied_page=denied_page,
    )

    return app
