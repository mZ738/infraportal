"""Verwaltung → Standard-Berechtigungen (seit 4.6.0). Nur für Admins; Daten: teamdefaults.py.

Je Sachgebiet die Rollen, die seine Mitglieder in den Anwendungen bekommen. Speichern ändert bei
bestehenden Mitgliedern nichts; dafür gibt es je Sachgebiet „Auf Mitglieder anwenden“ mit einer
Vorschau. Neue Mitglieder bekommen die Rollen beim Zuordnen (Verwaltung → Benutzer).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from .. import edits, teamdefaults
from ..config import group_apps
from ..repository import APP_ROLE_NONE, APP_ROLE_TITLES, Session, UserRow
from ..security import tokens_equal
from ..team_term import TERM
from . import form_edits
from .admin_permissions import SHORT_TITLES
from .common import _client_ip, logger
from .context import PortalContext

PATH = "/admin/team/standard"
APPLY_PATH = PATH + "/anwenden"


@dataclass(frozen=True)
class Line:
    """Eine Zeile der Tabelle: ein Sachgebiet mit seinen Standards und seinen Mitgliedern."""

    team: str
    roles: teamdefaults.Roles
    members: int
    pending: int
    """So viele Mitglieder bekämen beim Anwenden mindestens eine höhere Rolle."""

    def role_for(self, app: str) -> str:
        return self.roles.get(app, APP_ROLE_NONE)


@dataclass(frozen=True)
class Change:
    """Vorschau: ein Benutzer und die Rollen, die er bekäme."""

    user: UserRow
    raises: list[teamdefaults.Raise]


def create_router(ctx: PortalContext) -> APIRouter:
    router = APIRouter()
    settings = ctx.settings
    repository = ctx.repository
    audit = ctx.audit
    admin_session = ctx.admin_session
    render = ctx.render
    redirect = ctx.redirect
    login_redirect = ctx.login_redirect
    defaults = teamdefaults.TeamDefaults(ctx.database)

    def lines() -> list[Line]:
        rows = repository.user_rows()
        saved = defaults.all()
        names = teamdefaults.team_names(
            rows, ctx.suggestion_store.for_forms().get("team", []), saved
        )[: teamdefaults.MAX_TEAMS]
        found = []
        for name in names:
            wanted = teamdefaults.wanted_roles(saved, [name])
            members = teamdefaults.members(rows, name)
            pending = sum(1 for row in members if teamdefaults.raises_for(row, wanted))
            found.append(Line(name, wanted, len(members), pending))
        return found

    def changes(team: str) -> tuple[str, int, list[Change]]:
        """Schreibweise des Sachgebiets, Zahl der Mitglieder und wer was bekäme."""
        rows = repository.user_rows()
        saved = defaults.all()
        known = teamdefaults.team_names(rows, saved)
        name = next((item for item in known if item.casefold() == team.casefold()), "")
        if not name:
            raise StarletteHTTPException(status_code=404)
        wanted = teamdefaults.wanted_roles(saved, [name])
        members = teamdefaults.members(rows, name)
        found = [
            Change(row, raises)
            for row in members
            if (raises := teamdefaults.raises_for(row, wanted))
        ]
        return name, len(members), found

    def role_of(found: list[Line]) -> Callable[[str, str], str]:
        known = {line.team: line for line in found}
        return lambda team, app: known[team].role_for(app)

    def page(
        request: Request,
        session: Session,
        error: edits.EditConflictError | None = None,
        drafts: Mapping[tuple[str, str], str] | None = None,
    ) -> Response:
        groups = group_apps(settings.apps)
        found = lines()
        return render(
            request,
            "admin_team_defaults.html",
            session,
            active="admin",
            admin_tab="team-defaults",
            lines=found,
            groups=groups,
            role_titles={
                key: SHORT_TITLES.get(key, title) for key, title in APP_ROLE_TITLES.items()
            },
            apply_path=APPLY_PATH,
            error=error,
            drafts=drafts or {},
            form_seen=edits.mark(
                form_edits.role_cells(
                    {index: line.team for index, line in enumerate(found)},
                    [app.id for app in settings.apps],
                    role_of(found),
                )
            ),
            status_code=error.status_code if error else 200,
        )

    @router.get(PATH, response_class=HTMLResponse)
    def team_defaults(request: Request) -> Response:
        session = admin_session(request)
        if session is None:
            return login_redirect(PATH)
        return page(request, session)

    @router.post(PATH, response_class=HTMLResponse)
    async def team_defaults_save(request: Request) -> Response:
        """Speichert die Standards aller gezeigten Sachgebiete; Mitglieder bleiben unberührt."""
        session = await run_in_threadpool(admin_session, request)
        if session is None:
            return login_redirect(PATH)
        apps = [app.id for app in settings.apps]
        limit = teamdefaults.MAX_TEAMS * (len(apps) + 1) + 9
        # Die Prüfsummen aller Felder stehen in einem Feld.
        part = 300 + 64 * teamdefaults.MAX_TEAMS * len(apps)
        async with request.form(max_files=0, max_fields=limit, max_part_size=part) as form:
            values = {key: value for key, value in form.items() if isinstance(value, str)}
        if not tokens_equal(values.get("csrf_token", ""), session.csrf_token):
            raise StarletteHTTPException(status_code=403)
        wanted: dict[str, dict[str, str]] = {}
        for index in range(teamdefaults.MAX_TEAMS):
            team = values.get(f"team:{index}")
            if team is None:
                break
            roles = {app: values.get(f"role:{index}:{app}", APP_ROLE_NONE) for app in apps}
            if any(role not in APP_ROLE_TITLES for role in roles.values()):
                raise StarletteHTTPException(status_code=400)
            wanted[team] = roles
        actor, ip = session.user.username, _client_ip(request)

        def save() -> int:
            known = {line.team for line in lines()}
            shown = {index: team for index, team in enumerate(wanted) if team in known}
            sent = {
                form_edits.cell(index, app): role
                for index, team in shown.items()
                for app, role in wanted[team].items()
            }

            def current() -> dict[str, str]:
                return form_edits.role_cells(shown, apps, role_of(lines()))

            with edits.guard(
                ctx.database,
                "team-defaults",
                current,
                {**sent, edits.SEEN: values.get(edits.SEEN, "")},
                form_edits.role_titles(shown, {app.id: app.title for app in settings.apps}),
                session,
                merge=True,
            ) as guarded:
                merged = {**current(), **{name: sent[name] for name in guarded.mine}}
                changed = defaults.save(
                    {
                        team: {app: merged[form_edits.cell(index, app)] for app in apps}
                        for index, team in shown.items()
                    },
                    apps,
                )
            for target in changed:
                audit.record(
                    actor,
                    ip,
                    f"Standard-Berechtigungen des {TERM.genitive} ändern",
                    target=target[:200],
                )
            return len(changed)

        try:
            changed = await run_in_threadpool(save)
        except edits.EditConflictError as exc:
            drafts = {
                (team, app): exc.values[name]
                for index, team in enumerate(wanted)
                for app in apps
                if (name := form_edits.cell(index, app)) in exc.values
            }
            conflict = exc
            return await run_in_threadpool(lambda: page(request, session, conflict, drafts))
        logger.info(f"Standard-Berechtigungen durch %s geändert: %d {TERM.many}", actor, changed)
        message = "team_defaults_saved" if changed else "team_defaults_unchanged"
        return redirect(PATH + "?" + urlencode({"msg": message}))

    @router.get(APPLY_PATH, response_class=HTMLResponse)
    def team_defaults_preview(request: Request) -> Response:
        """Vorschau: welche Mitglieder welche Rolle bekämen. Ändert nichts."""
        session = admin_session(request)
        if session is None:
            return login_redirect(PATH)
        team, members, found = changes(request.query_params.get("team", "")[:200])
        return render(
            request,
            "admin_team_defaults_apply.html",
            session,
            active="admin",
            admin_tab="team-defaults",
            team=team,
            members=members,
            changes=found,
            app_titles={app.id: app.title for app in settings.apps},
            role_titles=APP_ROLE_TITLES,
            back=PATH,
            apply_path=APPLY_PATH,
        )

    @router.post(APPLY_PATH, response_class=HTMLResponse)
    async def team_defaults_apply(request: Request) -> Response:
        """Trägt die Standards eines Sachgebiets bei seinen Mitgliedern ein; hebt nur an."""
        session = await run_in_threadpool(admin_session, request)
        if session is None:
            return login_redirect(PATH)
        form = await ctx.read_form(request, session.csrf_token, max_fields=4)
        actor, ip = session.user.username, _client_ip(request)

        def apply() -> int:
            team, _, found = changes(form.get("team", "")[:200])
            done = 0
            for change in found:
                raised = defaults.apply(change.user.username, [team])
                if raised:
                    done += 1
                    audit.record(
                        actor,
                        ip,
                        f"Standard-Berechtigungen des {TERM.genitive} eintragen",
                        target=(
                            f"{change.user.username}: {teamdefaults.describe(raised)} ({team})"
                        )[:200],
                    )
            return done

        done = await run_in_threadpool(apply)
        logger.info("Standard-Berechtigungen durch %s angewendet: %d Benutzer", actor, done)
        message = "team_defaults_applied" if done else "team_defaults_nothing"
        return redirect(PATH + "?" + urlencode({"msg": message}))

    return router
