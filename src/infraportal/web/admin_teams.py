"""Verwaltung → „Team fehlt“ (seit 3.45.0). Nur für Admins; Daten: teamgaps.py."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response
from starlette.concurrency import run_in_threadpool

from .. import teamgaps
from ..audit import note as audit_note
from ..fielderrors import FormError
from ..monitoring.pushchecks import PushCheckRepository
from ..repository import Session
from ..sap.repository import SapRepository
from ..team_term import TERM
from ..teams import check_team
from .context import PortalContext

PATH = "/admin/team"
_MAX_TARGET = 200


def create_router(ctx: PortalContext) -> APIRouter:
    router = APIRouter()
    settings = ctx.settings
    database = ctx.database
    admin_session = ctx.admin_session
    render = ctx.render
    read_form = ctx.read_form
    redirect = ctx.redirect
    login_redirect = ctx.login_redirect

    def sources() -> teamgaps.Sources:
        app = ctx.certificates_app
        if app is None or not settings.certificates.monitoring.enabled:
            return teamgaps.Sources()
        return teamgaps.Sources(monitor_views=app.state.monitor.views)

    def page(
        request: Request,
        session: Session,
        *,
        error: FormError | None = None,
        error_key: str = "",
        team: str = "",
        chosen: frozenset[int] = frozenset(),
        all_chosen: bool = False,
    ) -> Response:
        sections = teamgaps.collect(database, settings, sources())
        return render(
            request,
            "admin_teams.html",
            session,
            active="admin",
            admin_tab="teams",
            sections=sections,
            total=sum(section.total for section in sections),
            error=error,
            error_key=error_key,
            team_value=team,
            chosen=chosen,
            all_chosen=all_chosen,
            max_rows=teamgaps.MAX_ROWS,
            team_options=ctx.suggestion_store.for_forms().get("team", []),
            status_code=400 if error else 200,
        )

    def note(request: Request, session: Session, action: str, target: str) -> None:
        if len(target) > _MAX_TARGET:
            target = target[: _MAX_TARGET - 1] + "…"
        audit_note(request, ctx.audit, session.user.username, action, target=target)

    @router.get(PATH, response_class=HTMLResponse)
    def teams_page(request: Request) -> Response:
        session = admin_session(request)
        if session is None:
            return login_redirect(PATH)
        return page(request, session)

    @router.post(PATH + "/zuordnen", response_class=HTMLResponse)
    async def teams_assign(request: Request) -> Response:
        session = await run_in_threadpool(admin_session, request)
        if session is None:
            return login_redirect(PATH)
        form = await read_form(request, session.csrf_token, max_fields=teamgaps.MAX_ASSIGN + 5)
        key = form.get("section", "")
        # Seit 3.46.0: „alle“ = jeder Eintrag des Abschnitts ohne Sachgebiet, auch nicht angezeigte.
        everything = form.get("all", "") == "1"
        raw_ids = [value for name, value in form.items() if name.startswith("id-")]
        ids = sorted({int(value) for value in raw_ids if value.isascii() and value.isdigit()})
        errors: dict[str, str] = {}
        team = ""
        try:
            team = check_team(form.get("team", ""))
        except ValueError as exc:
            errors["team"] = str(exc)
        if key not in teamgaps.BULK:
            errors["ids"] = "In diesem Abschnitt lässt sich nicht hier zuordnen."
        elif everything:
            pass
        elif not ids:
            errors["ids"] = "Bitte mindestens einen Eintrag auswählen."
        elif len(ids) > teamgaps.MAX_ASSIGN:
            errors["ids"] = f"Höchstens {teamgaps.MAX_ASSIGN} Einträge auf einmal."
        result = None
        if not errors:
            result = await run_in_threadpool(
                teamgaps.assign, database, key, ids, team, everything=everything
            )
            if not result.names:
                errors["ids"] = (
                    f"Keiner der Einträge ließ sich zuordnen ({result.reason})."
                    if result.skipped
                    else f"Die gewählten Einträge haben schon ein {TERM.one}."
                )
        if errors or result is None:
            return await run_in_threadpool(
                lambda: page(
                    request,
                    session,
                    error=FormError(errors),
                    error_key=key,
                    team=form.get("team", ""),
                    chosen=frozenset(ids),
                    all_chosen=everything,
                )
            )
        target = f"{team} ({len(result.names)}): " + ", ".join(result.names)
        if result.skipped:
            target = f"{target}; {result.skipped} ausgelassen: {result.reason}"
        await run_in_threadpool(note, request, session, f"{TERM.one} zuordnen", target)
        message = "teams_assigned_skipped" if result.skipped else "teams_assigned"
        # Der Reiter des Abschnitts bleibt vorn (ohne Anker: die Meldung steht über den Reitern).
        return redirect(f"{PATH}?msg={message}&section={key}")

    @router.post(PATH + "/regeln", response_class=HTMLResponse)
    async def teams_rules(request: Request) -> Response:
        session = await run_in_threadpool(admin_session, request)
        if session is None:
            return login_redirect(PATH)
        await read_form(request, session.csrf_token)
        appliers: dict[str, teamgaps.RuleApplier] = {
            "sap": SapRepository(database).apply_team_rules,
            "push": PushCheckRepository(database).apply_team_rules,
        }
        done = await run_in_threadpool(teamgaps.apply_rules, settings, appliers)
        await run_in_threadpool(
            note,
            request,
            session,
            f"{TERM.one}-Regeln anwenden",
            ", ".join(f"{key}: {count}" for key, count in done.items()) or "keine Regeln",
        )
        return redirect(f"{PATH}?msg=teams_rules")

    return router
