"""Ersteinrichtung, Anmeldung und Abmeldung."""

from __future__ import annotations

from datetime import timedelta
from urllib.parse import urlsplit

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response
from starlette.concurrency import run_in_threadpool

from ..audit import ACTOR_SYSTEM
from ..fielderrors import FormError
from ..repository import LOGIN_DISABLED, LOGIN_INACTIVE, LOGIN_LOCAL_BLOCKED
from ..security import MIN_PASSWORD_LENGTH, PasswordPolicyError, new_token, tokens_equal
from ..setup_code import clear_code, ensure_code, normalize_code
from . import auto_update
from .common import (
    _LOGIN_CSRF_COOKIE,
    PASSWORD_CHANGE_TARGET,
    _client_ip,
    logger,
    safe_next_path,
    session_cookie_name,
)
from .context import PortalContext
from .setup_steps import entry as setup_entry
from .start_page import start_target

ACCOUNT_PACED = "gedrosselt (Konto)"
"""Ergebnis, wenn der weiche Zähler je Konto den Versuch zurückstellt."""


def create_router(ctx: PortalContext) -> APIRouter:
    router = APIRouter()
    settings = ctx.settings
    session_cookie = session_cookie_name(settings.cookie_secure)
    repository = ctx.repository
    audit = ctx.audit
    updates = auto_update.service(ctx)
    setup_file = ctx.setup_file
    ad_login = ctx.ad_login
    login_throttle = ctx.login_throttle
    ad_throttle = ctx.ad_throttle
    ip_throttle = ctx.ip_throttle
    account_pace = ctx.account_pace
    throttle_notes = ctx.throttle_notes
    password_checks = ctx.password_checks
    current_session = ctx.current_session
    render = ctx.render
    read_form = ctx.read_form
    redirect = ctx.redirect
    set_cookie = ctx.set_cookie
    origin = ctx.origin
    app_of = ctx.app_of
    local_first = ctx.local_first
    ad_sign_in = ctx.ad_sign_in

    # --- Ersteinrichtung --------------------------------------------------------------------
    # Solange es keinen Benutzer gibt, führt jeder Weg hierher. Danach ist die Seite zu.

    def setup_page(
        request: Request,
        token: str,
        *,
        error: ValueError | str | None = None,
        username: str = "",
        status_code: int = 200,
    ) -> Response:
        return render(
            request,
            "setup.html",
            None,
            login_csrf=token,
            error=error,
            username=username,
            min_password_length=MIN_PASSWORD_LENGTH,
            status_code=status_code,
        )

    @router.get("/setup", response_class=HTMLResponse)
    def setup_form(request: Request) -> Response:
        if repository.count_users() > 0:
            return redirect("/login")
        ensure_code(setup_file)
        token = request.cookies.get(_LOGIN_CSRF_COOKIE)
        if not token or len(token) > 128:
            token = new_token()
        response = setup_page(request, token)
        set_cookie(response, _LOGIN_CSRF_COOKIE, token, max_age=3600)
        return response

    @router.post("/setup", response_class=HTMLResponse)
    async def setup_submit(request: Request) -> Response:
        cookie_token = request.cookies.get(_LOGIN_CSRF_COOKIE)
        form = await read_form(request, cookie_token)
        if await run_in_threadpool(repository.count_users) > 0:
            return redirect("/login")
        ip = _client_ip(request)
        username = form.get("username", "").strip()[:64]
        password = form.get("password", "")
        key = f"setup|{ip}"
        # Dieselbe Drosselung wie bei der Anmeldung: Der Code lässt sich nicht durchprobieren.
        if not ip_throttle.try_acquire(ip):
            allowed = False
        elif not login_throttle.try_acquire(key):
            ip_throttle.release(ip)
            allowed = False
        else:
            allowed = True
        if not allowed:
            logger.warning("Ersteinrichtung gedrosselt für %s", ip)
            if throttle_notes.first(f"setup|{ip}"):
                await run_in_threadpool(
                    audit.record, "-", ip, "Ersteinrichtung", outcome="gedrosselt"
                )
            return setup_page(
                request,
                cookie_token or "",
                error="Zu viele Fehlversuche. Bitte später erneut versuchen.",
                username=username,
                status_code=429,
            )
        expected = await run_in_threadpool(ensure_code, setup_file)
        if not tokens_equal(normalize_code(form.get("code", "")), expected):
            logger.warning("Ersteinrichtung mit falschem Code von %s", ip)
            await run_in_threadpool(
                audit.record, "-", ip, "Ersteinrichtung", outcome="falscher Code"
            )
            return setup_page(
                request,
                cookie_token or "",
                error=FormError.one("code", "Der Einrichtungscode stimmt nicht."),
                username=username,
                status_code=400,
            )
        login_throttle.reset(key)
        ip_throttle.release(ip)
        if password != form.get("repeat", ""):
            return setup_page(
                request,
                cookie_token or "",
                error=FormError.one("repeat", "Die Passwörter stimmen nicht überein."),
                username=username,
                status_code=400,
            )

        def create() -> tuple[str, str] | None:
            user = repository.create_first_admin(username, password)
            if user is None:
                return None
            token, _ = repository.create_session(
                user, timedelta(hours=settings.session_ttl_hours), **origin(request)
            )
            repository.record_login(user)
            clear_code(setup_file)
            return token, user.username

        try:
            async with password_checks:
                created = await run_in_threadpool(create)
        except ValueError as exc:
            field = "password" if isinstance(exc, PasswordPolicyError) else "username"
            return setup_page(
                request,
                cookie_token or "",
                error=FormError.one(field, f"{exc}."),
                username=username,
                status_code=400,
            )
        if created is None:
            return redirect("/login")
        token, name = created
        logger.info("Ersteinrichtung abgeschlossen: Admin %s von %s", name, ip)
        await run_in_threadpool(audit.record, name, ip, "Ersteinrichtung")
        response = redirect("/")
        set_cookie(response, session_cookie, token, max_age=settings.session_ttl_hours * 3600)
        response.delete_cookie(_LOGIN_CSRF_COOKIE, path="/")
        return response

    @router.get("/login", response_class=HTMLResponse)
    def login_form(request: Request) -> Response:
        next_path = safe_next_path(request.query_params.get("next"))
        if current_session(request) is not None:
            return redirect(next_path or "/")
        if repository.count_users() == 0:
            return redirect("/setup")
        token = request.cookies.get(_LOGIN_CSRF_COOKIE)
        if not token or len(token) > 128:
            token = new_token()
        response = render(
            request,
            "login.html",
            None,
            login_csrf=token,
            error=None,
            next_path=next_path,
            ad_login=ad_login is not None,
            update_notice=updates.notice(with_version=False),
            ad_domain=settings.ad_login.domains[0] if len(settings.ad_login.domains) == 1 else "",
        )
        set_cookie(response, _LOGIN_CSRF_COOKIE, token, max_age=3600)
        return response

    @router.post("/login", response_class=HTMLResponse)
    async def login(request: Request) -> Response:
        cookie_token = request.cookies.get(_LOGIN_CSRF_COOKIE)
        form = await read_form(request, cookie_token)
        username = form.get("username", "").strip()
        password = form.get("password", "")
        next_path = safe_next_path(form.get("next"))

        ip = _client_ip(request)
        key = f"{ip}|{username.lower()}"
        # Versuch vor der Prüfung zählen (atomar), bei Erfolg zurücknehmen.
        if not ip_throttle.try_acquire(ip):
            allowed = False
        elif not login_throttle.try_acquire(key):
            ip_throttle.release(ip)
            allowed = False
        else:
            allowed = True
        if not allowed:
            error = "Zu viele Fehlversuche. Bitte später erneut versuchen."
            logger.warning("Login gedrosselt für %s (Benutzer %r)", ip, username[:64])
            # Je Adresse ein Eintrag je 15 Minuten, sonst füllt ein Angreifer das Protokoll.
            if throttle_notes.first(f"login|{ip}"):
                await run_in_threadpool(
                    audit.record, username[:64], ip, "Anmeldung", outcome="gedrosselt"
                )
        else:
            # local_first fragt die Datenbank (local_role): im Threadpool, nur wenn nötig.
            via_ad = ad_login is not None and (
                ad_login.is_ad_name(username)
                or (
                    ad_login.accepts_plain(username)
                    and not await run_in_threadpool(local_first, username)
                )
            )
            # Je Adresse und Konto, gleich wie der Name geschrieben ist.
            ad_key = f"{ip}|{ad_login.throttle_key(username)}" if via_ad and ad_login else ""
            detail = ""
            # Lokale Konten zusätzlich je Konto über alle Adressen, auch Namen ohne Konto: Sonst
            # verriete die Drosselung, welche Namen es gibt.
            account = username.lower()[:256]
            if via_ad and not ad_throttle.try_acquire(ad_key):
                user, outcome = None, "gedrosselt (AD)"
            elif via_ad:
                user, outcome, detail = await run_in_threadpool(ad_sign_in, username, password)
            elif not account_pace.try_acquire(account):
                # Ohne Passwortprüfung: zählt nicht gegen Adresse und Namen.
                login_throttle.release(key)
                ip_throttle.release(ip)
                user, outcome = None, ACCOUNT_PACED
            else:
                async with password_checks:
                    user, outcome = await run_in_threadpool(
                        lambda: repository.check_login(
                            username, password, inactive_days=settings.user_inactive_days
                        )
                    )
                if user is not None:
                    account_pace.release(account)
                if user is not None and not settings.ad_login.local_allowed(user.is_admin):
                    user, outcome = None, LOGIN_LOCAL_BLOCKED
            if user is not None:
                if via_ad:
                    ad_throttle.reset(ad_key)
                login_throttle.reset(key)
                ip_throttle.release(ip)
                previous = request.cookies.get(session_cookie)

                def start_session() -> str:
                    # Sitzungswechsel: eine beim Login mitgebrachte Sitzung endet.
                    if previous and len(previous) <= 128:
                        repository.delete_session(previous)
                    token, _ = repository.create_session(
                        user,
                        timedelta(hours=settings.session_ttl_hours),
                        via_ad=via_ad,
                        **origin(request),
                    )
                    repository.record_login(user)
                    return token

                token = await run_in_threadpool(start_session)
                change = user.must_change_password and not via_ad
                # Rücksprung in eine Anwendung ohne Recht: Startseite statt 403.
                next_app = app_of(urlsplit(next_path).path) if next_path else None
                if next_app is not None and not user.can_use(next_app):
                    next_path = None
                # Seit 4.7.0: Ohne verlangtes Ziel führt die Anmeldung zur Standardseite des
                # Kontos, solange der Benutzer sie öffnen darf (start_page.py); sonst zur
                # Startseite. Die verlangte Passwortänderung geht vor.
                own_start = None
                if not change and (next_path or "/") == "/":
                    stored = await run_in_threadpool(repository.start_page_of, user.username)
                    own_start = start_target(user, settings.apps, stored)
                target = PASSWORD_CHANGE_TARGET if change else own_start or next_path or "/"
                if not change:
                    # Seit 4.10.0: Fehlt dem Konto etwas, das der Einrichtungs-Dialog anbietet
                    # (setup_steps.py), führt die Anmeldung einmalig dorthin; das Ziel bleibt
                    # als ``next`` erhalten. Nach einer verlangten Passwortänderung: account.py.
                    wizard = await run_in_threadpool(setup_entry, ctx, user, own_start or next_path)
                    target = wizard or target
                response = redirect(target)
                set_cookie(
                    response, session_cookie, token, max_age=settings.session_ttl_hours * 3600
                )
                response.delete_cookie(_LOGIN_CSRF_COOKIE, path="/")
                logger.info("Anmeldung erfolgreich: %s von %s", user.username, ip)
                await run_in_threadpool(audit.record, user.username, ip, "Anmeldung")
                return response
            logger.warning("Anmeldung %s für Benutzer %r von %s", outcome, username[:64], ip)
            # Gedrosselt je Konto: ein Eintrag je Konto und 15 Minuten, wie bei den Adressen.
            if outcome != ACCOUNT_PACED or throttle_notes.first(f"account|{account}"):
                await run_in_threadpool(
                    audit.record, username[:64], ip, "Anmeldung", target=detail, outcome=outcome
                )
            if outcome == LOGIN_INACTIVE:
                await run_in_threadpool(
                    audit.record,
                    ACTOR_SYSTEM,
                    "",
                    "Benutzer sperren",
                    target=f"{username[:64]}: inaktiv seit {settings.user_inactive_days} Tagen",
                )
            # Gesperrt oder inaktiv erfährt nur, wer das richtige Passwort kennt.
            if outcome == ACCOUNT_PACED:
                error = "Zu viele Fehlversuche. Bitte in einigen Sekunden erneut versuchen."
            elif outcome in (LOGIN_DISABLED, LOGIN_INACTIVE):
                error = "Das Konto ist gesperrt. Ein Admin kann es wieder freigeben."
            elif outcome == LOGIN_LOCAL_BLOCKED:
                error = "Bitte mit dem AD-Konto anmelden: benutzer@domäne oder DOMÄNE\\benutzer."
            elif outcome == "AD: AD nicht erreichbar":
                error = "Das AD ist gerade nicht erreichbar. Bitte später erneut versuchen."
            elif ad_login is not None:
                # Mit AD-Anmeldung derselbe Text für beide Wege: Zwei Texte verrieten, welche
                # Namen lokale Konten sind (bis 2.6.3).
                error = "Anmeldung abgelehnt: Name oder Passwort falsch oder kein Zugang."
            else:
                error = "Benutzername oder Passwort ist falsch."
        notice = await run_in_threadpool(updates.notice, with_version=False)
        return render(
            request,
            "login.html",
            None,
            login_csrf=cookie_token,
            error=error,
            username=username[:256],
            next_path=next_path,
            ad_login=ad_login is not None,
            update_notice=notice,
            ad_domain=settings.ad_login.domains[0] if len(settings.ad_login.domains) == 1 else "",
            status_code=401,
        )

    @router.post("/logout")
    async def logout(request: Request) -> Response:
        session = await run_in_threadpool(current_session, request)
        if session is None:
            return redirect("/login")
        await read_form(request, session.csrf_token)
        token = request.cookies.get(session_cookie)
        if token:
            await run_in_threadpool(repository.delete_session, token)
        await run_in_threadpool(
            audit.record, session.user.username, _client_ip(request), "Abmeldung"
        )
        response = redirect("/login?msg=logged_out")
        # Auch das Löschen muss die Regeln des Vorsatzes __Host- erfüllen, sonst wirkt es nicht.
        response.delete_cookie(
            session_cookie, path="/", secure=settings.cookie_secure, httponly=True
        )
        return response

    return router
