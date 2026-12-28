"""Verwaltung: Berechtigungen (seit 3.18.0), die Rollen vieler Benutzer auf einer Seite."""

from __future__ import annotations

from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from .. import teamdefaults
from ..config import group_apps
from ..paging import paginate
from ..repository import APP_ROLE_TITLES, ROLE_ADMIN, Session
from ..role_info import ROLE_INFO
from ..security import tokens_equal
from .common import USER_GAPS, _client_ip, _filter_users, _user_filter, logger
from .context import PortalContext

PAGE_SIZE = 50
"""Benutzer je Seite; mit neun Anwendungen sind das 450 Auswahlfelder in einem Formular."""
KEEP = ""
"""Wert der Zeile „alle angezeigten“: nichts ändern."""
SHORT_TITLES = {"none": "–", "viewer": "Lesen", "user": "Benutzer"}  # noqa: RUF001
"""Kurze Beschriftung der Rollen in der Tabelle, damit neun Spalten nebeneinander passen."""


def create_router(ctx: PortalContext) -> APIRouter:
    router = APIRouter()
    settings = ctx.settings
    repository = ctx.repository
    audit = ctx.audit
    admin_session = ctx.admin_session
    render = ctx.render
    redirect = ctx.redirect
    login_redirect = ctx.login_redirect

    def chosen_group(raw: str) -> str:
        """Name der gewählten Gruppe (seit 3.33.0) oder leer für alle Anwendungen."""
        wanted = raw.strip().casefold()
        return next((g.name for g in group_apps(settings.apps) if g.name.casefold() == wanted), "")

    def address(
        q: str,
        page: int,
        message: str = "",
        group: str = "",
        chosen: tuple[str, str] = ("", ""),
    ) -> str:
        query = {
            "q": q,
            "team": chosen[0],
            "ohne": chosen[1],
            "group": group,
            "page": str(page) if page > 1 else "",
            "msg": message,
        }
        found = {key: value for key, value in query.items() if value}
        return "/admin/permissions" + ("?" + urlencode(found) if found else "")

    def shown_rows(q: str, raw_page: str, chosen: tuple[str, str]):
        """Seit 4.6.0 auch nach Sachgebiet und danach, wem etwas fehlt (``chosen``)."""
        rows = repository.user_rows()
        enabled = {app.id for app in settings.apps}
        found = _filter_users(rows, q, team=chosen[0], gap=chosen[1], apps=enabled)
        current = paginate(len(found), raw_page, PAGE_SIZE)
        return rows, found, current, found[current.start : current.end]

    def page(request: Request, session: Session) -> Response:
        q = request.query_params.get("q", "").strip()[:100]
        group = chosen_group(request.query_params.get("group", ""))
        all_groups = group_apps(settings.apps)
        groups = tuple(g for g in all_groups if g.name == group) or all_groups
        chosen = _user_filter(request.query_params)
        rows, found, current, shown = shown_rows(q, request.query_params.get("page", "1"), chosen)
        team_names = teamdefaults.team_names(rows, ctx.suggestion_store.for_forms().get("team", []))
        chosen = (teamdefaults.spelling(team_names, chosen[0]), chosen[1])
        return render(
            request,
            "admin_permissions.html",
            session,
            active="admin",
            admin_tab="permissions",
            users=shown,
            q=q,
            team=chosen[0],
            gap=chosen[1],
            user_gaps=USER_GAPS,
            team_filter_options=team_names,
            pager_page=current,
            page_url=lambda n: address(q, n, group=group, chosen=chosen),
            group=group,
            group_tabs=[("", "Alle", address(q, 1, chosen=chosen))]
            + [(g.name, g.name, address(q, 1, group=g.name, chosen=chosen)) for g in all_groups],
            total=len(found),
            all_total=len(rows),
            first_index=current.start + 1,
            last_index=current.start + len(shown),
            groups=groups,
            app_count=sum(len(g.apps) for g in groups),
            app_role_titles={
                key: SHORT_TITLES.get(key, title) for key, title in APP_ROLE_TITLES.items()
            },
            keep=KEEP,
            role_info=ROLE_INFO,
        )

    @router.get("/admin/permissions", response_class=HTMLResponse)
    def admin_permissions(request: Request) -> Response:
        session = admin_session(request)
        if session is None:
            return login_redirect("/admin/permissions")
        return page(request, session)

    @router.post("/admin/permissions", response_class=HTMLResponse)
    async def admin_permissions_save(request: Request) -> Response:
        """Speichert alle geänderten Rollen der gezeigten Seite; Admins bleiben unberührt."""
        session = await run_in_threadpool(admin_session, request)
        if session is None:
            return login_redirect("/admin/permissions")
        apps = [app.id for app in settings.apps]
        limit = PAGE_SIZE * (len(apps) + 1) + len(apps) + 10
        async with request.form(max_files=0, max_fields=limit, max_part_size=300) as form:
            values = {key: value for key, value in form.items() if isinstance(value, str)}
        if not tokens_equal(values.get("csrf_token", ""), session.csrf_token):
            raise StarletteHTTPException(status_code=403)
        q = values.get("q", "").strip()[:100]
        raw_page = values.get("page", "1")
        group = chosen_group(values.get("group", ""))
        chosen = _user_filter(values)
        for_all = {app: values.get(f"all:{app}", KEEP) for app in apps}
        if any(role != KEEP and role not in APP_ROLE_TITLES for role in for_all.values()):
            raise StarletteHTTPException(status_code=400)
        wanted: dict[str, dict[str, str]] = {}
        for index in range(PAGE_SIZE):
            username = values.get(f"user:{index}")
            if username is None:
                # Zeilen von Admins haben keine Felder; die Nummern haben deshalb Lücken.
                continue
            wanted[username] = {}
            for app in apps:
                role = for_all[app] if for_all[app] != KEEP else values.get(f"role:{index}:{app}")
                if role is None:
                    continue
                if role not in APP_ROLE_TITLES:
                    raise StarletteHTTPException(status_code=400)
                wanted[username][app] = role
        actor, ip = session.user.username, _client_ip(request)

        def apply() -> int:
            known = {row.username: row for row in repository.user_rows()}
            changed = 0
            for username, roles in wanted.items():
                row = known.get(username)
                if row is None or row.role == ROLE_ADMIN:
                    continue
                done = []
                for app, role in roles.items():
                    if row.role_for(app) != role:
                        repository.set_app_role(username, app, role)
                        done.append(f"{app}={role}")
                if done:
                    changed += 1
                    target = f"{username}: {', '.join(done)}"
                    audit.record(actor, ip, "Rolle in Anwendung ändern", target=target)
            return changed

        changed = await run_in_threadpool(apply)
        logger.info("Berechtigungen durch %s geändert: %d Benutzer", actor, changed)
        # Die Anzeige begrenzt die Seite selbst auf den gültigen Bereich.
        number = paginate(PAGE_SIZE * 100_000, raw_page, PAGE_SIZE).number
        message = "permissions_saved" if changed else "permissions_unchanged"
        return redirect(address(q, number, message, group, chosen))

    return router
