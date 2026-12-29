"""Berichte: die Anmerkung zum Zeitraum schreiben, ändern und löschen (reports/notes.py)."""

from __future__ import annotations

from collections.abc import Mapping

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from ...repository import Session
from ...team_term import TERM
from ...ui.kit import SessionDep, posted, recorded, require_write
from ..kinds import KINDS, Kind
from ..notes import NoteChangedError, clean_text, writable
from ..period import Period
from .context import ReportsContext

FIELDS = ("report", "period", "team", "text", "seen", "confirm")
CHANGED = (
    "Die Anmerkung wurde inzwischen geändert oder gelöscht. Oben steht der aktuelle Stand; bitte"
    " prüfen und noch einmal speichern."
)


def create_router(ctx: ReportsContext) -> APIRouter:
    router = APIRouter()
    notes = ctx.notes

    def target(request: Request, fields: Mapping[str, str]) -> tuple[Kind, Period, str]:
        """Bericht, Zeitraum und Team aus dem Formular, geprüft wie beim Öffnen der Seite."""
        require_write(request)
        kind = KINDS.get(fields["report"])
        period = ctx.period_of(fields["period"])
        if kind is None or period is None:
            raise StarletteHTTPException(status_code=404)
        if kind.app:
            ctx.require(request, kind.app)
        team = fields["team"]
        if team and not (kind.by_team and team in ctx.teams()):
            raise StarletteHTTPException(status_code=404)
        if not writable(team):
            raise StarletteHTTPException(status_code=403)
        return kind, period, team

    def name(kind: Kind, period: Period, team: str) -> str:
        return f"{kind.title} {period.title}" + (f", {TERM.one} {team}" if team else "")

    def back(kind: Kind, period: Period, team: str, message: str) -> Response:
        return RedirectResponse(f"{kind.href(period, team)}&msg={message}", status_code=303)

    def again(
        request: Request,
        session: Session,
        where: tuple[Kind, Period, str],
        text: str,
        error: ValueError | str,
        status_code: int,
    ) -> Response:
        """Das Formular noch einmal, mit dem eingegebenen Text und der Meldung."""
        kind, period, team = where
        return ctx.page(
            request,
            session,
            "note.html",
            "" if kind.path == "/" else kind.path,
            period,
            team,
            status_code=status_code,
            note_text=text,
            note_error=error,
        )

    @router.post("/anmerkung")
    async def save(request: Request, session: SessionDep) -> Response:
        fields = await posted(request, session, *FIELDS)

        def handle() -> Response:
            where = target(request, fields)
            try:
                text = clean_text(fields["text"])
                with recorded(
                    ctx.note, request, session, "Anmerkung zum Bericht speichern", name(*where)
                ):
                    notes.save(*where, text, session.user.username, fields["seen"])
            except NoteChangedError:
                return again(request, session, where, fields["text"], CHANGED, 409)
            except ValueError as exc:
                return again(request, session, where, fields["text"], exc, 400)
            return back(*where, "note_saved")

        return await run_in_threadpool(handle)

    @router.post("/anmerkung/delete")
    async def delete(request: Request, session: SessionDep) -> Response:
        fields = await posted(request, session, *FIELDS)

        def handle() -> Response:
            where = target(request, fields)
            if fields["confirm"] != "1":
                return back(*where, "note_confirm")
            try:
                with recorded(
                    ctx.note, request, session, "Anmerkung zum Bericht löschen", name(*where)
                ):
                    notes.delete(*where, fields["seen"])
            except NoteChangedError:
                return back(*where, "note_changed")
            return back(*where, "note_deleted")

        return await run_in_threadpool(handle)

    return router
