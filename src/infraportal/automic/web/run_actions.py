"""Automic: einen Lauf abbrechen oder neu starten (seit 3.67.0).

Bis 3.66.x blieben beide in der AWI; seither gehen sie aus dem Portal: Rolle „Benutzer“ in der
Anwendung, Rückfrage, Eintrag im
Änderungsprotokoll. Abbrechen nur für Läufe, die laut letztem Abruf noch nicht beendet sind (mit
ihren Kindern), Neustart nur für beendete. Automic prüft selbst noch einmal und lehnt ab, was
nicht geht; die Meldung nennt dann den HTTP-Status.
"""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from ...ui.kit import SessionDep, posted, require_write
from ..client import ACTION_CANCEL, ACTION_RESTART, AutomicError
from ..evaluate import STATS_RUNS, profile
from ..repository import Run
from .common import PREFIX
from .context import AutomicContext

ACTION_TITLES = {ACTION_CANCEL: "abbrechen", ACTION_RESTART: "neu starten"}
AUDIT_ACTIONS = {
    ACTION_CANCEL: "Automic-Lauf abbrechen",
    ACTION_RESTART: "Automic-Lauf neu starten",
}


def allowed(run: Run) -> tuple[str, ...]:
    """Aktionen für einen Lauf nach dem gespeicherten Stand."""
    return (ACTION_CANCEL,) if run.end_time is None else (ACTION_RESTART,)


def create_router(ctx: AutomicContext) -> APIRouter:
    repository, config, sync, render = ctx.repository, ctx.config, ctx.sync, ctx.render
    note = ctx.note
    router = APIRouter()

    def load(run_id: str, action: str) -> Run:
        if not (run_id.isascii() and run_id.isdigit() and len(run_id) <= 12):
            raise StarletteHTTPException(status_code=404)
        run = repository.run(int(run_id))
        if run is None or action not in ACTION_TITLES:
            raise StarletteHTTPException(status_code=404)
        return run

    @router.get("/runs/{run_id}/aktion", response_class=HTMLResponse)
    def confirm(request: Request, session: SessionDep, run_id: str, was: str = "") -> Response:
        require_write(request)
        run = load(run_id, was)
        if was not in allowed(run):
            return RedirectResponse(f"{PREFIX}/runs/{run.run_id}?msg=not_allowed", status_code=303)
        return render(
            request,
            "run_action.html",
            session,
            run=run,
            action=was,
            title=ACTION_TITLES[was],
            stats=profile(repository.recent_ok(STATS_RUNS, [run.name]).get(run.name, [])),
        )

    @router.post("/runs/{run_id}/aktion")
    async def act(request: Request, session: SessionDep, run_id: str) -> Response:
        require_write(request)
        form = await posted(request, session, "action", "confirm")
        action = form["action"]

        def handle() -> Response:
            run = load(run_id, action)
            target = f"{run.name} (Lauf {run.run_id})"
            page = f"{PREFIX}/runs/{run.run_id}"
            if not config.enabled:
                return RedirectResponse(f"{page}?msg=off", status_code=303)
            if action not in allowed(run):
                note(request, session, AUDIT_ACTIONS[action], target, "nicht erlaubt")
                return RedirectResponse(f"{page}?msg=not_allowed", status_code=303)
            if form["confirm"] != "1":
                return RedirectResponse(f"{page}/aktion?was={action}&msg=confirm", status_code=303)
            try:
                new_run = sync.client.change_status(run.run_id, action)
            except AutomicError as exc:
                note(request, session, AUDIT_ACTIONS[action], target, "fehlgeschlagen")
                return render(
                    request,
                    "run_action.html",
                    session,
                    run=run,
                    action=action,
                    title=ACTION_TITLES[action],
                    stats=None,
                    problem=str(exc),
                )
            if action == ACTION_RESTART:
                detail = f"{target}, neuer Lauf {new_run}" if new_run else target
                note(request, session, AUDIT_ACTIONS[action], detail, "neu gestartet")
                msg = "restarted"
            else:
                note(request, session, AUDIT_ACTIONS[action], target, "abgebrochen")
                msg = "cancelled"
            suffix = f"&neu={new_run}" if new_run and action == ACTION_RESTART else ""
            return RedirectResponse(f"{page}?msg={msg}{suffix}", status_code=303)

        return await run_in_threadpool(handle)

    return router
