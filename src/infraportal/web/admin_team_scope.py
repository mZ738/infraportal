"""Verwaltung → Teams: der Schalter „eingeschränkt“ je Sachgebiet. Nur für Admins.

Daten und Regel: teamrestrictions.py. Ein Benutzer ist eingeschränkt, wenn alle seine
Sachgebiete eingeschränkt sind; die Seite zeigt je Sachgebiet die Mitglieder und wie viele davon
gerade eingeschränkt sind.
"""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from .. import teamdefaults
from ..security import tokens_equal
from ..team_term import TERM
from ..teamrestrictions import TeamRestrictions
from .common import _FLASH_MESSAGES, _client_ip, logger
from .context import PortalContext

PATH = "/admin/teams"

MESSAGES = {
    "team_scope_saved": ("success", "Die Einschränkung der {TERM.many} ist gespeichert."),
    "team_scope_unchanged": ("info", "Es wurde nichts geändert."),
}
_FLASH_MESSAGES.update(MESSAGES)


@dataclass(frozen=True)
class Line:
    """Eine Zeile der Tabelle: ein Sachgebiet mit Schalter und Mitgliedern."""

    team: str
    restricted: bool
    members: int
    limited: int
    """So viele Mitglieder sind gerade eingeschränkt (alle ihre Sachgebiete sind es)."""


def create_router(ctx: PortalContext) -> APIRouter:
    router = APIRouter()
    repository = ctx.repository
    audit = ctx.audit
    admin_session = ctx.admin_session
    restrictions = TeamRestrictions(ctx.database)

    def lines() -> list[Line]:
        rows = repository.user_rows()
        marked = restrictions.all()
        names = teamdefaults.team_names(
            rows, ctx.suggestion_store.for_forms().get("team", []), marked
        )[: teamdefaults.MAX_TEAMS]
        keys = {name.casefold() for name in marked}
        found = []
        for name in names:
            members = teamdefaults.members(rows, name)
            limited = sum(1 for row in members if row.teams is not None)
            found.append(Line(name, name.casefold() in keys, len(members), limited))
        return found

    @router.get(PATH, response_class=HTMLResponse)
    def team_scope(request: Request) -> Response:
        session = admin_session(request)
        if session is None:
            return ctx.login_redirect(PATH)
        return ctx.render(
            request,
            "admin_team_scope.html",
            session,
            active="admin",
            admin_tab="team-scope",
            lines=lines(),
            path=PATH,
        )

    @router.post(PATH, response_class=HTMLResponse)
    async def team_scope_save(request: Request) -> Response:
        """Speichert den Schalter aller gezeigten Sachgebiete."""
        session = await run_in_threadpool(admin_session, request)
        if session is None:
            return ctx.login_redirect(PATH)
        limit = teamdefaults.MAX_TEAMS * 2 + 8
        async with request.form(max_files=0, max_fields=limit, max_part_size=300) as form:
            values = {key: value for key, value in form.items() if isinstance(value, str)}
        if not tokens_equal(values.get("csrf_token", ""), session.csrf_token):
            raise StarletteHTTPException(status_code=403)
        wanted: dict[str, bool] = {}
        for index in range(teamdefaults.MAX_TEAMS):
            team = values.get(f"team:{index}")
            if team is None:
                break
            wanted[team] = values.get(f"restricted:{index}") == "1"
        actor, ip = session.user.username, _client_ip(request)

        def save() -> int:
            known = {line.team.casefold() for line in lines()}
            changed = restrictions.save(
                {team: flag for team, flag in wanted.items() if team.casefold() in known}, actor
            )
            for target in changed:
                audit.record(
                    actor, ip, f"Einschränkung des {TERM.genitive} ändern", target=target[:200]
                )
            return len(changed)

        changed = await run_in_threadpool(save)
        logger.info(f"Einschränkung der {TERM.many} durch %s geändert: %d", actor, changed)
        message = "team_scope_saved" if changed else "team_scope_unchanged"
        return ctx.redirect(PATH + "?" + urlencode({"msg": message}))

    return router
