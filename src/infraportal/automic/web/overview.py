"""Automic: Übersicht und Fehlläufe als geklärt markieren."""

from __future__ import annotations

from collections.abc import Mapping

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from ...alertnotes import CLEARED, AlertNote, NotClearableError
from ...clearmark import clean_reason
from ...db import utc_now
from ...repository import Session
from ...ui.kit import SessionDep, posted, require_write
from ..evaluate import (
    STATE_FAILED,
    STATE_OK,
    STATE_OTHER,
    STATE_RUNNING,
    STATUS_FAILED,
    evaluate,
)
from .common import PREFIX
from .context import AutomicContext


def create_router(ctx: AutomicContext) -> APIRouter:
    repository, config, render, note = ctx.repository, ctx.config, ctx.render, ctx.note
    alert_notes = ctx.alert_notes
    router = APIRouter()

    def mark(request: Request, session: Session, name: str, raw: str) -> AlertNote:
        """Klärt bis zum jüngsten beendeten Fehllauf des Objekts."""
        now = utc_now()
        moments = [
            run.activation_time
            for run in evaluate(repository, config, now).failed
            if run.name == name and run.status in STATUS_FAILED
        ]
        if not moments:
            raise NotClearableError("Es gibt keinen beendeten Fehllauf mehr zu klären")
        until, reason = max(moments), clean_reason(raw)
        repository.mark_cleared(name, until, by=session.user.username, now=now, reason=reason)
        target = f"{name}, bis {until:%Y-%m-%d %H:%M} UTC"
        note(request, session, "Automic-Fehllauf als geklärt markieren", target, "geklärt")
        return AlertNote(
            CLEARED,
            session.user.username,
            alertname="AutomicJobFehler",
            match={"name": name},
            reason=reason,
        )

    def from_alert(
        request: Request, session: Session, labels: Mapping[str, str], reason: str
    ) -> AlertNote:
        """Seit 5.0.0: dasselbe aus der Alarmliste, das Objekt steht in den Labels."""
        return mark(request, session, labels.get("name", "").strip()[:200], reason)

    if alert_notes is not None:
        alert_notes.offer("AutomicJobFehler", ctx.app, from_alert)

    @router.get("/", response_class=HTMLResponse)
    def overview(request: Request, session: SessionDep) -> Response:
        result = evaluate(repository, config, utc_now())
        shown = set(config.types)
        totals: dict[str, int] = dict.fromkeys(
            (STATE_OK, STATE_FAILED, STATE_RUNNING, STATE_OTHER), 0
        )
        for (kind, state), count in result.counts.items():
            if kind in shown:
                totals[state] += count
        return render(
            request,
            "overview.html",
            session,
            result=result,
            totals=totals,
            silence_limit=config.silence_minutes,
            types=", ".join(config.types),
            clearable=STATUS_FAILED,
        )

    @router.post("/geklaert")
    async def clear(request: Request, session: SessionDep) -> Response:
        """Seit 3.63.0: Fehlläufe eines Objekts als geklärt markieren oder wieder öffnen.

        Geklärt gilt bis zum jüngsten beendeten Fehllauf des Objekts; ein später aktivierter
        Lauf, der scheitert, meldet sich wieder.
        """
        require_write(request)
        form = await posted(request, session, "name", "reason", "reopen")
        name = form["name"].strip()[:200]

        def handle() -> str:
            if form["reopen"] == "1":
                result = evaluate(repository, config, utc_now())
                if any(run.name == name for run in result.cleared) and repository.reopen(name):
                    note(request, session, "Automic-Fehllauf wieder öffnen", name, "geöffnet")
                    return "reopened"
                return "nothing"
            try:
                hint = mark(request, session, name, form["reason"])
            except NotClearableError:
                return "nothing"
            if alert_notes is not None:
                alert_notes.announce(hint)
            return "cleared"

        outcome = await run_in_threadpool(handle)
        return RedirectResponse(f"{PREFIX}/?msg={outcome}#fehlgeschlagen", status_code=303)

    return router
