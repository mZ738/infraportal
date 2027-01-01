"""Verwaltung: Benutzer und Sitzungen."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from .. import audit as audit_entries
from .. import edits, teamdefaults
from ..config import group_apps
from ..fielderrors import FormError
from ..paging import page_url, paginate
from ..repository import APP_ROLE_TITLES, ROLE_TITLES, Session
from ..security import MIN_PASSWORD_LENGTH, PasswordPolicyError
from ..team_term import TERM
from . import form_edits
from .common import (
    _AUDIT_PAGE_SIZE,
    _USERS_PAGE_SIZE,
    USER_GAPS,
    _client_ip,
    _filter_users,
    _user_filter,
    logger,
    session_cookie_name,
)
from .context import PortalContext

_MAX_TEAM_FIELDS = 443
"""Benutzer, Listenzustand, CSRF, Prüfsummen und bis zu 200 Sachgebiete."""


def create_router(ctx: PortalContext) -> APIRouter:
    router = APIRouter()
    settings = ctx.settings
    session_cookie = session_cookie_name(settings.cookie_secure)
    repository = ctx.repository
    team_defaults = teamdefaults.TeamDefaults(ctx.database)
    audit = ctx.audit
    password_checks = ctx.password_checks
    admin_session = ctx.admin_session
    render = ctx.render
    read_form = ctx.read_form
    redirect = ctx.redirect
    login_redirect = ctx.login_redirect

    def users_page(
        request: Request,
        session: Session,
        *,
        error: ValueError | str | None = None,
        status_code: int = 200,
        q: str | None = None,
        page: str | None = None,
        open_user: str = "",
        new_user: Mapping[str, str] | None = None,
        chosen: tuple[str, str] | None = None,
    ) -> Response:
        """Benutzerliste: Suche, 20 je Seite, jeder Benutzer aufklappbar.

        ``q``/``page`` kommen aus der Adresse oder, nach einer Aktion mit Fehler, aus dem Formular;
        ebenso ``chosen``, die Filter Sachgebiet und „Zeigen“ (seit 4.6.0).
        """
        q = (request.query_params.get("q", "") if q is None else q).strip()[:100]
        raw_page = request.query_params.get("page", "1") if page is None else page
        team, gap = _user_filter(request.query_params) if chosen is None else chosen
        rows = repository.user_rows()
        enabled = {app.id for app in settings.apps}
        found = _filter_users(rows, q, team=team, gap=gap, apps=enabled)
        team_names = teamdefaults.team_names(rows, ctx.suggestion_store.for_forms().get("team", []))
        team = teamdefaults.spelling(team_names, team)
        current = paginate(len(found), raw_page, _USERS_PAGE_SIZE)
        pages, number, start = current.pages, current.number, current.start
        shown = found[current.start : current.end]
        open_user = open_user or request.query_params.get("open", "")
        if len(shown) == 1:
            open_user = shown[0].username

        def page_url(n: int) -> str:
            query = {"q": q, "team": team, "ohne": gap, "page": str(n) if n > 1 else ""}
            query = {key: value for key, value in query.items() if value}
            return "/admin/users" + ("?" + urlencode(query) if query else "")

        return render(
            request,
            "admin_users.html",
            session,
            active="admin",
            admin_tab="users",
            users=shown,
            q=q,
            team=team,
            gap=gap,
            user_gaps=USER_GAPS,
            team_filter_options=team_names,
            pager_page=current,
            page=number,
            pages=pages,
            page_url=page_url,
            total=len(found),
            all_total=len(rows),
            first_index=start + 1,
            last_index=start + len(shown),
            open_user=open_user,
            team_seen=lambda row: edits.mark(
                form_edits.team_values(row.member_teams, row.lead_teams)
            ),
            role_titles=ROLE_TITLES,
            app_role_titles=APP_ROLE_TITLES,
            all_apps=settings.apps,
            all_app_groups=group_apps(settings.apps),
            team_options=ctx.suggestion_store.for_forms().get("team", []),
            min_password_length=MIN_PASSWORD_LENGTH,
            error=error,
            new_user=new_user or {},
            status_code=status_code,
        )

    async def admin_action(
        request: Request,
        action: str,
        target_field: str,
        run: Callable[[dict[str, str]], None],
        message: str | Callable[[], str],
        field_of: Callable[[ValueError], str] | None = None,
        *,
        max_fields: int = 10,
        describe: Callable[[dict[str, str]], str] | None = None,
    ) -> Response:
        """Gemeinsamer Ablauf der Verwaltungsaktionen; ``run`` meldet Fehler per ValueError.

        ``field_of`` ordnet einen Fehler einem Feld zu (Formular "Benutzer anlegen"); die Seite
        zeigt ihn dann am Feld und behält die Eingaben außer dem Passwort.
        """
        session = await run_in_threadpool(admin_session, request)
        if session is None:
            return login_redirect("/admin/users")
        form = await read_form(request, session.csrf_token, max_fields=max_fields)
        target = form.get(target_field, "").strip()
        actor, ip = session.user.username, _client_ip(request)
        # Suche und Seite der Liste bleiben erhalten, der bearbeitete Benutzer ist aufgeklappt.
        list_q, list_page = form.get("list_q", ""), form.get("list_page", "1")
        chosen = _user_filter(form, "list_")
        if target.lower() == actor.lower() and action in {
            "Rolle ändern",
            "Rolle in Anwendung ändern",
            "Benutzer löschen",
            "Passwortänderung verlangen",
            "Benutzer sperren",
        }:
            return await run_in_threadpool(
                lambda: users_page(
                    request,
                    session,
                    error="Das eigene Konto ändert hier ein anderer Admin.",
                    status_code=400,
                    q=list_q,
                    page=list_page,
                    chosen=chosen,
                    open_user=target,
                )
            )
        problem: ValueError | str | None = None
        # Seit 3.70.2: Die Kontoaktionen des Repositorys schreiben diesen Eintrag in ihrer
        # eigenen Transaktion; nur Aktionen ohne diesen Weg protokolliert der Ablauf danach.
        entry = audit_entries.Pending(
            actor, ip, action, target=(describe(form) if describe else target)[:200]
        )

        def run_recorded(values: dict[str, str]) -> None:
            with audit_entries.pending(entry):
                run(values)

        try:
            async with password_checks:
                await run_in_threadpool(run_recorded, form)
        except ValueError as exc:
            problem = FormError.one(field_of(exc), str(exc)) if field_of else str(exc)
        if problem is not None:
            await run_in_threadpool(
                audit.record, actor, ip, action, target=target, outcome="Fehler"
            )
            return await run_in_threadpool(
                lambda: users_page(
                    request,
                    session,
                    error=problem,
                    status_code=400,
                    q=list_q,
                    page=list_page,
                    chosen=chosen,
                    open_user="" if field_of else target,
                    new_user=form if field_of else None,
                )
            )
        logger.info("%s durch %s: %s", action, actor, target)
        if not entry.written:
            await run_in_threadpool(audit.record, actor, ip, action, target=entry.target)
        query = {
            "msg": message if isinstance(message, str) else message(),
            "q": list_q.strip()[:100],
            "team": chosen[0],
            "ohne": chosen[1],
            "page": list_page,
            "open": target,
        }
        return redirect(
            "/admin/users?" + urlencode({k: v for k, v in query.items() if v and v != "1"})
        )

    @router.get("/admin/users", response_class=HTMLResponse)
    def admin_users(request: Request) -> Response:
        session = admin_session(request)
        if session is None:
            return login_redirect("/admin/users")
        return users_page(request, session)

    @router.post("/admin/users/new", response_class=HTMLResponse)
    async def admin_user_new(request: Request) -> Response:
        def run(form: dict[str, str]) -> None:
            repository.create_user(
                form.get("username", ""),
                form.get("password", ""),
                form.get("role", ""),
                must_change_password=form.get("must_change") == "1",
            )

        def field_of(exc: ValueError) -> str:
            if isinstance(exc, PasswordPolicyError):
                return "password"
            return "role" if "Rolle" in str(exc) else "username"

        return await admin_action(
            request, "Benutzer anlegen", "username", run, "user_added", field_of
        )

    @router.post("/admin/users/role", response_class=HTMLResponse)
    async def admin_user_role(request: Request) -> Response:
        def run(form: dict[str, str]) -> None:
            repository.set_role(form.get("username", ""), form.get("role", ""))

        return await admin_action(request, "Rolle ändern", "username", run, "role_changed")

    @router.post("/admin/users/app-role", response_class=HTMLResponse)
    async def admin_user_app_role(request: Request) -> Response:
        def run(form: dict[str, str]) -> None:
            repository.set_app_role(
                form.get("username", ""), form.get("app", ""), form.get("role", "")
            )

        return await admin_action(
            request, "Rolle in Anwendung ändern", "username", run, "app_role_changed"
        )

    def chosen_teams(form: dict[str, str]) -> tuple[str, ...]:
        """Sachgebiete aus dem Formular (Felder team-1 …). Ob der Benutzer damit eingeschränkt
        ist, steht nicht mehr am Benutzer: Es folgt aus den Schaltern der Sachgebiete
        (Verwaltung → Teams, ``teamrestrictions.py``)."""
        return tuple(
            value for name, value in sorted(form.items()) if name.startswith("team-") and value
        )

    def chosen_leads(form: dict[str, str]) -> tuple[str, ...]:
        """Sachgebiete mit dem Haken „Leitung“ (Felder lead-1 …, seit 3.51.0)."""
        return tuple(
            value for name, value in sorted(form.items()) if name.startswith("lead-") and value
        )

    @router.post("/admin/users/teams", response_class=HTMLResponse)
    async def admin_user_teams(request: Request) -> Response:
        """Sachgebiete eines Benutzers (seit 3.48.0, auch bei Admins). Die Einschränkung
        folgt aus den Schaltern der Sachgebiete (teamrestrictions.py; nie bei Admins)."""

        raised: list[teamdefaults.Raise] = []
        sees_all: list[bool] = []
        session = await run_in_threadpool(admin_session, request)
        actor = session.user.username if session else ""

        def run(form: dict[str, str]) -> None:
            teams = chosen_teams(form)
            username = form.get("username", "")
            before = {
                team.casefold()
                for row in repository.user_rows()
                if row.username == username
                for team in row.member_teams
            }

            def current() -> dict[str, str]:
                row = next((r for r in repository.user_rows() if r.username == username), None)
                return form_edits.team_values(row.member_teams, row.lead_teams) if row else {}

            leads = chosen_leads(form)
            sent = {
                **form_edits.team_values(teams, leads),
                edits.SEEN: form.get(edits.SEEN, ""),
            }
            titles = {"teams": TERM.many, "leads": "Leitung"}
            if session is None:  # admin_action leitet dann schon um
                return
            try:
                with edits.guard(
                    ctx.database, f"user-teams/{username}", current, sent, titles, session
                ):
                    repository.set_teams(username, teams or None, leads=leads)
            except edits.EditConflictError:
                raise ValueError(
                    f"Nicht gespeichert: {TERM.many} von {username} wurden inzwischen geändert."
                    " Die Haken zeigen den aktuellen Stand."
                ) from None
            # Für die Meldung: Sieht der Benutzer mit diesen Sachgebieten alles?
            sees_all.append(
                all(row.teams is None for row in repository.user_rows() if row.username == username)
            )
            # Seit 4.6.0: Für neu dazugekommene Sachgebiete deren Standard-Berechtigungen
            # eintragen (nur anheben). Was er schon hatte, löst nichts aus.
            added = [team for team in teams if " ".join(team.split()).casefold() not in before]
            raised.extend(team_defaults.apply(username, added))
            if raised:
                audit.record(
                    actor,
                    _client_ip(request),
                    f"Standard-Berechtigungen des {TERM.genitive} eintragen",
                    target=f"{username}: {teamdefaults.describe(raised)}"[:200],
                )

        def describe(form: dict[str, str]) -> str:
            what = ", ".join(chosen_teams(form)) or f"kein {TERM.one}"
            leads = chosen_leads(form)
            if leads:
                what += "; Leitung: " + ", ".join(leads)
            return f"{form.get('username', '').strip()}: {what}"

        return await admin_action(
            request,
            f"{TERM.many} des Benutzers setzen",
            "username",
            run,
            # Seit 4.7.0: Wer nicht eingeschränkt ist, sieht mit den neuen Rollen alles.
            lambda: (
                ("user_teams_set_roles_all" if sees_all[-1] else "user_teams_set_roles")
                if raised
                else "user_teams_set"
            ),
            max_fields=_MAX_TEAM_FIELDS,
            describe=describe,
        )

    @router.post("/admin/users/ad-account", response_class=HTMLResponse)
    async def admin_user_ad_account(request: Request) -> Response:
        def run(form: dict[str, str]) -> None:
            repository.set_ad_account(form.get("username", ""), form.get("ad_account", ""))

        return await admin_action(request, "AD-Konto setzen", "username", run, "ad_account_set")

    @router.post("/admin/users/azdo-name", response_class=HTMLResponse)
    async def admin_user_azdo_name(request: Request) -> Response:
        """Leert das Konto eines Benutzers in Azure DevOps. Setzen lässt es sich hier nicht
        mehr: Das Portal liest es mit dem Zugriffstoken der Person (Konto → Azure DevOps)."""

        def run(form: dict[str, str]) -> None:
            if form.get("azdo_name", "").strip():
                raise ValueError(
                    "Das Konto in Azure DevOps wird nicht von Hand eingetragen; das Portal liest"
                    " es mit dem Zugriffstoken des Benutzers"
                )
            repository.set_azdo_name(form.get("username", ""), "")

        return await admin_action(
            request, "Azure-DevOps-Konto leeren", "username", run, "azdo_name_cleared"
        )

    @router.post("/admin/users/password", response_class=HTMLResponse)
    async def admin_user_password(request: Request) -> Response:
        def run(form: dict[str, str]) -> None:
            repository.set_password(
                form.get("username", ""),
                form.get("password", ""),
                must_change_password=form.get("must_change") == "1",
            )

        return await admin_action(request, "Passwort setzen", "username", run, "user_password_set")

    @router.post("/admin/users/disable", response_class=HTMLResponse)
    async def admin_user_disable(request: Request) -> Response:
        state: dict[str, bool] = {}

        def run(form: dict[str, str]) -> None:
            state["off"] = form.get("disabled") == "1"
            repository.set_disabled(
                form.get("username", ""), state["off"], "von einem Admin" if state["off"] else ""
            )

        response = await admin_action(request, "Benutzer sperren", "username", run, "user_disabled")
        if not state.get("off", True) and response.status_code == 303:
            # Dieselbe Stelle der Liste wie bei den anderen Aktionen, nur mit der passenden Meldung.
            response.headers["location"] = response.headers["location"].replace(
                "msg=user_disabled", "msg=user_enabled"
            )
        return response

    @router.get("/admin/users/sessions", response_class=HTMLResponse)
    def admin_user_sessions(request: Request) -> Response:
        session = admin_session(request)
        if session is None:
            return login_redirect("/admin/users")
        username = request.query_params.get("username", "")[:64]
        if username not in repository.list_users():
            raise StarletteHTTPException(status_code=404)
        return render(
            request,
            "admin_user_sessions.html",
            session,
            active="admin",
            admin_tab="users",
            target=username,
            sessions=repository.list_sessions(
                username, current_token=request.cookies.get(session_cookie)
            ),
        )

    @router.post("/admin/users/sessions/end", response_class=HTMLResponse)
    async def admin_user_sessions_end(request: Request) -> Response:
        session = await run_in_threadpool(admin_session, request)
        if session is None:
            return login_redirect("/admin/users")
        form = await read_form(request, session.csrf_token)
        username = str(form.get("username", ""))[:64]
        raw = str(form.get("session", ""))
        try:
            ended = await run_in_threadpool(
                lambda: repository.end_sessions(
                    username,
                    session_id=int(raw) if raw.isdigit() else None,
                    keep_token=request.cookies.get(session_cookie),
                )
            )
        except ValueError as exc:
            raise StarletteHTTPException(status_code=404) from exc
        await run_in_threadpool(
            audit.record,
            session.user.username,
            _client_ip(request),
            "Sitzungen beenden",
            target=f"{username}: {ended}",
        )
        return redirect(
            "/admin/users/sessions?" + urlencode({"username": username, "msg": "sessions_ended"})
        )

    @router.get("/admin/sessions", response_class=HTMLResponse)
    def admin_sessions(request: Request) -> Response:
        """Alle offenen Sitzungen auf einen Blick, die zuletzt aktive zuerst."""
        session = admin_session(request)
        if session is None:
            return login_redirect("/admin/sessions")
        total, users = repository.count_open_sessions()
        current = paginate(total, request.query_params.get("page"), _AUDIT_PAGE_SIZE)
        return render(
            request,
            "admin_sessions.html",
            session,
            active="admin",
            admin_tab="sessions",
            sessions=repository.open_sessions(
                current_token=request.cookies.get(session_cookie),
                limit=_AUDIT_PAGE_SIZE,
                offset=current.start,
            ),
            session_users=users,
            page=current,
            page_url=lambda number: "/admin/sessions" + page_url({}, number),
        )

    @router.post("/admin/sessions/end", response_class=HTMLResponse)
    async def admin_sessions_end(request: Request) -> Response:
        session = await run_in_threadpool(admin_session, request)
        if session is None:
            return login_redirect("/admin/sessions")
        form = await read_form(request, session.csrf_token)
        raw = str(form.get("session", ""))
        if not (raw.isascii() and raw.isdigit() and len(raw) < 10):
            raise StarletteHTTPException(status_code=404)
        shown = str(form.get("owner", "")) or None
        owner = await run_in_threadpool(
            lambda: repository.end_session_by_id(
                int(raw), keep_token=request.cookies.get(session_cookie), owner=shown
            )
        )
        if owner is None:
            raise StarletteHTTPException(status_code=404)
        await run_in_threadpool(
            audit.record,
            session.user.username,
            _client_ip(request),
            "Sitzungen beenden",
            target=f"{owner}: 1",
        )
        return redirect("/admin/sessions?msg=sessions_ended")

    @router.post("/admin/users/must-change", response_class=HTMLResponse)
    async def admin_user_must_change(request: Request) -> Response:
        form_value: dict[str, bool] = {}

        def run(form: dict[str, str]) -> None:
            form_value["on"] = form.get("required") == "1"
            repository.set_must_change_password(form.get("username", ""), form_value["on"])

        response = await admin_action(
            request, "Passwortänderung verlangen", "username", run, "must_change_set"
        )
        if not form_value.get("on", True) and response.status_code == 303:
            response.headers["location"] = response.headers["location"].replace(
                "msg=must_change_set", "msg=must_change_cleared"
            )
        return response

    @router.post("/admin/users/delete", response_class=HTMLResponse)
    async def admin_user_delete(request: Request) -> Response:
        def run(form: dict[str, str]) -> None:
            # Wie bei allen Löschvorgängen: ohne angehakte Bestätigung lehnt der Server ab.
            if form.get("confirm") != "1":
                raise ValueError("Bitte das Löschen bestätigen.")
            repository.delete_user(form.get("username", ""))

        return await admin_action(request, "Benutzer löschen", "username", run, "user_deleted")

    return router
