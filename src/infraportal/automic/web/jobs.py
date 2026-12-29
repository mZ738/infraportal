"""Automic: Liste der Jobs und das Löschen, wenn ein Job in Automic abgeschaltet ist."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from ...clearmark import clean_reason
from ...db import utc_now
from ...paging import page_url, paginate
from ...repository import Session
from ...security import tokens_equal
from ...ui.kit import SessionDep, form_str, require_write
from ..evaluate import evaluate
from ..jobs import FINDING_TITLES, MAX_JOBS, JobStore, findings, ordered
from ..reported import ReportedCheck, matching
from .common import PAGE_SIZE, PREFIX
from .context import AutomicContext

MAX_NAME = 200
_MAX_FIELDS = 2 * MAX_JOBS + 10
ONLY_FINDINGS = "befund"


@dataclass(frozen=True)
class _Posted:
    names: tuple[str, ...]
    checks: frozenset[int]
    reason: str
    confirmed: bool


async def _read(request: Request, session: Session) -> _Posted:
    async with request.form(max_files=0, max_fields=_MAX_FIELDS) as form:
        if not tokens_equal(form_str(form.get("csrf_token")), session.csrf_token):
            raise StarletteHTTPException(status_code=403)
        names = [form_str(raw).strip()[:MAX_NAME] for raw in form.getlist("name")]
        checks = [form_str(raw) for raw in form.getlist("check")]
        return _Posted(
            names=tuple(dict.fromkeys(name for name in names if name)),
            checks=frozenset(
                int(raw) for raw in checks if raw.isascii() and raw.isdigit() and len(raw) <= 12
            ),
            reason=clean_reason(form_str(form.get("reason"))),
            confirmed=form_str(form.get("confirm")) == "1",
        )


def create_router(ctx: AutomicContext) -> APIRouter:
    repository, config, render, note = ctx.repository, ctx.config, ctx.render, ctx.note
    store, reported = JobStore(repository.database), ctx.reported
    router = APIRouter()

    def candidates(session: Session, names: Sequence[str]) -> list[ReportedCheck]:
        return matching(names, reported.all(session)) if reported is not None else []

    def back(msg: str) -> Response:
        return RedirectResponse(f"{PREFIX}/jobs?msg={msg}", status_code=303)

    def confirm_page(request: Request, session: Session, names: Sequence[str]) -> Response:
        jobs = store.find(names, config.types)
        if not jobs:
            return back("job_gone")
        listed = {name.upper() for name in config.startable}
        return render(
            request,
            "job_delete.html",
            session,
            jobs=jobs,
            findings=findings(evaluate(repository, config, utc_now())),
            finding_titles=FINDING_TITLES,
            still_startable=[job.name for job in jobs if job.name.upper() in listed],
            checks=candidates(session, [job.name for job in jobs]),
        )

    @router.get("/jobs", response_class=HTMLResponse)
    def jobs_page(
        request: Request, session: SessionDep, q: str = "", nur: str = "", page: str = "1"
    ) -> Response:
        found = findings(evaluate(repository, config, utc_now()))
        query = q.strip()[:MAX_NAME]
        needle = query.casefold()
        jobs = [
            job
            for job in ordered(store.all(config.types), found)
            if needle in job.name.casefold() and (nur != ONLY_FINDINGS or job.name in found)
        ]
        filters = {"q": query, "nur": ONLY_FINDINGS if nur == ONLY_FINDINGS else ""}
        filters = {key: value for key, value in filters.items() if value}
        shown = paginate(len(jobs), page, PAGE_SIZE)
        return render(
            request,
            "jobs.html",
            session,
            jobs=jobs[shown.start : shown.end],
            total=len(jobs),
            page=shown,
            page_url=lambda number: page_url(filters, number),
            filters=filters,
            findings=found,
            finding_titles=FINDING_TITLES,
        )

    @router.get("/jobs/loeschen", response_class=HTMLResponse)
    def ask(request: Request, session: SessionDep, name: str = "") -> Response:
        """Rückfrage für einen Job, aus der Übersicht und von der Seite eines Laufs."""
        require_write(request)
        return confirm_page(request, session, [name.strip()[:MAX_NAME]])

    @router.post("/jobs/loeschen", response_class=HTMLResponse)
    async def delete(request: Request, session: SessionDep) -> Response:
        """Ohne Bestätigung die Rückfrage für die angehakten Jobs, sonst das Löschen."""
        require_write(request)
        form = await _read(request, session)

        def handle() -> Response:
            if not form.names:
                return back("job_none")
            if len(form.names) > MAX_JOBS:
                return back("job_many")
            if not form.confirmed:
                return confirm_page(request, session, form.names)
            now, done = utc_now(), []
            for job in store.find(form.names, config.types):
                runs = store.delete(job.name, now=now)
                if not runs:
                    continue
                done.append(job.name)
                counted = "1 Lauf" if runs == 1 else f"{runs} Läufe"
                target = f"{job.name} ({counted})"
                if form.reason:
                    target += f", Grund: {form.reason}"
                note(request, session, "Automic-Job löschen", target, "gelöscht")
            if not done:
                return back("job_gone")
            if reported is not None and form.checks:
                # Nur was die Rückfrage angeboten hat.
                offered = {check.id for check in candidates(session, done)}
                reported.delete(request, session, sorted(form.checks & offered))
            return back("job_deleted" if len(done) == 1 else "jobs_deleted")

        return await run_in_threadpool(handle)

    return router
