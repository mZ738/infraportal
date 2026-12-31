"""Dokumentation: Prüfung („geprüft bis“), Pflegeliste, gemeldete Fehler, „hilfreich?“ und
Beobachten."""

from __future__ import annotations

from datetime import date, timedelta

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from ... import teamscope
from ...config import FIREWALL_APP, SYSTEMS_APP
from ...dates import format_day, parse_day
from ...db import utc_now
from ...security import tokens_equal
from ...ui.kit import SessionDep, posted, require_write
from ..gaps import REF_KINDS, Gaps, find_gaps
from ..notify import KIND_REPORT, Notice
from ..readability import LEVEL_PENDING
from ..repository import STATUS_DRAFT, STATUS_UNCHECKED, Doc
from .common import PREFIX, flagged, href, ratings
from .context import DocsContext
from .products import FOLDER

SOON_DAYS = 30
MAX_BULK = 500


def _until(raw: str) -> date | None:
    try:
        return parse_day(raw)
    except ValueError:
        return None


def create_router(ctx: DocsContext) -> APIRouter:
    router = APIRouter()
    docs = ctx.docs
    flow = ctx.flow

    def own(doc_id: int) -> Doc:
        doc = docs.get(doc_id)
        if doc is None or doc.missing_since is not None or not teamscope.allows(doc.team):
            raise StarletteHTTPException(status_code=404)
        return doc

    def owner_in(team: str, raw: str) -> int | None:
        """Die gewählte Person, wenn sie in diesem Sachgebiet zuständig sein kann."""
        if not raw.isdigit():
            return None
        wanted = int(raw)
        return next((p.id for p in ctx.people(team) if p.id == wanted), None)

    def gaps(session: SessionDep, team: str, environment: str, product: str) -> Gaps | None:
        """Server und Produkte ohne Dokument; nur, wer Server auch in ihrer Anwendung sieht."""
        may = ctx.allowed(session)
        if ctx.inventory is None or not (may(SYSTEMS_APP) or may(FIREWALL_APP)):
            return None
        return find_gaps(
            ctx.inventory(),
            docs.referenced(REF_KINDS),
            docs.pages_in(FOLDER),
            team=team,
            environment=environment.strip(),
            product=product.strip(),
        )

    @router.get("/care")
    def care(
        request: Request,
        session: SessionDep,
        team: str = "",
        umgebung: str = "",
        produkt: str = "",
    ) -> Response:
        """Pflegeliste: was zuzuordnen, zu prüfen oder zu reparieren ist."""
        teams = ctx.teams()
        for name in teams:
            ctx.sync(name)
        chosen = next((name for name in teams if name.casefold() == team.casefold()), "")
        today = ctx.today()
        yesterday = today - timedelta(days=1)
        rated = ratings(docs, chosen)
        return ctx.render(
            request,
            "care.html",
            session,
            teams=teams,
            team=chosen,
            today=today,
            unassigned=docs.unassigned(chosen),
            overdue=docs.due(yesterday, chosen),
            soon=docs.due(today + timedelta(days=SOON_DAYS), chosen, after=yesterday),
            missing=docs.missing(chosen),
            broken=docs.broken_links(chosen),
            exports=ctx.exports(),
            machine=flagged(rated),
            machine_pending=sum(1 for _, rating in rated if rating.level == LEVEL_PENDING),
            reports=flow.open_reports(chosen),
            changes=flow.open_changes(chosen),
            people=ctx.people(chosen) if chosen else [],
            proposal=ctx.review.proposal((chosen,), today) if chosen else today,
            gaps=gaps(session, chosen, umgebung, produkt),
            gap_filter={"umgebung": umgebung.strip()[:200], "produkt": produkt.strip()[:200]},
            own_folders={name.casefold(): name for name in teams},
            systems_link=ctx.allowed(session)(SYSTEMS_APP),
            firewall_link=ctx.allowed(session)(FIREWALL_APP),
        )

    @router.post("/review/{doc_id:int}")
    async def review(request: Request, session: SessionDep, doc_id: int) -> Response:
        require_write(request)
        fields = await posted(request, session, "action", "owner", "until", "status", max_fields=6)

        def handle() -> Response:
            doc = own(doc_id)
            today = ctx.today()
            now = utc_now()
            owner = owner_in(doc.team, fields["owner"])
            until = _until(fields["until"])
            if owner is None or until is None or until < today:
                return RedirectResponse(href(doc.parts) + "?msg=review-bad", status_code=303)
            by = session.user.username
            confirming = fields["action"] == "confirm"
            ctx.review.assign(
                [doc.id], owner, until, by=by, today=today, now=now, confirming=confirming
            )
            if confirming:
                ctx.review.confirm(doc, None, by=by, today=today, now=now)
                ctx.note(request, session, "Dokument als geprüft bestätigen", doc.path)
                return RedirectResponse(href(doc.parts) + "?msg=confirmed", status_code=303)
            if fields["status"] in (STATUS_DRAFT, STATUS_UNCHECKED):
                docs.set_status(doc.id, fields["status"], now)
            ctx.note(
                request,
                session,
                "Prüfung des Dokuments einstellen",
                f"{doc.path}: geprüft bis {format_day(until)}",
            )
            return RedirectResponse(href(doc.parts) + "?msg=review", status_code=303)

        return await run_in_threadpool(handle)

    @router.post("/assign")
    async def assign(request: Request, session: SessionDep) -> Response:
        """Mehrere Dokumente aus „noch zuzuordnen“ auf einmal zuordnen."""
        require_write(request)
        async with request.form(max_files=0, max_fields=MAX_BULK + 8) as form:
            token = form.get("csrf_token")
            if not tokens_equal(token if isinstance(token, str) else "", session.csrf_token):
                raise StarletteHTTPException(status_code=403)
            chosen = [int(v) for v in form.getlist("doc") if isinstance(v, str) and v.isdigit()]
            values = {name: form.get(name) for name in ("team", "owner", "until")}
        fields = {name: value if isinstance(value, str) else "" for name, value in values.items()}

        def handle() -> Response:
            parts = ctx.locate(fields["team"])
            team = parts[0]
            back = f"{PREFIX}/care?team={team}"
            today = ctx.today()
            owner = owner_in(team, fields["owner"])
            until = _until(fields["until"])
            wanted = [
                doc.id
                for doc in (docs.get(number) for number in chosen[:MAX_BULK])
                if doc is not None and doc.team.casefold() == team.casefold()
            ]
            if owner is None or until is None or until < today or not wanted:
                return RedirectResponse(back + "&msg=review-bad", status_code=303)
            ctx.review.assign(
                wanted, owner, until, by=session.user.username, today=today, now=utc_now()
            )
            ctx.note(
                request,
                session,
                "Dokumente zuordnen",
                f"{team}: {len(wanted)} Dokumente, geprüft bis {format_day(until)}",
            )
            return RedirectResponse(back + "&msg=assigned", status_code=303)

        return await run_in_threadpool(handle)

    @router.post("/report/{doc_id:int}")
    async def report(request: Request, session: SessionDep, doc_id: int) -> Response:
        """„Fehler melden“: auch mit der Rolle „Nur-Lesen“."""
        fields = await posted(request, session, "text", max_fields=3)

        def handle() -> Response:
            doc = own(doc_id)
            text = fields["text"].strip()
            if not text:
                return RedirectResponse(href(doc.parts) + "?msg=report-bad", status_code=303)
            flow.report(doc.id, session.user.username, text, utc_now())
            ctx.note(request, session, "Fehler im Dokument melden", doc.path)
            wanted = [doc.owner_id] if doc.owner_id not in (None, session.user.id) else []
            task = ctx.announce(
                [user_id for user_id in wanted if user_id is not None],
                Notice(
                    KIND_REPORT,
                    ctx.today().isoformat(),
                    f"Fehler gemeldet: {doc.title}",
                    f"{session.user.label} hat im Dokument einen Fehler gemeldet.",
                    text[:200],
                    f"{PREFIX}/{doc.id}",
                ),
            )
            return RedirectResponse(
                href(doc.parts) + "?msg=reported", status_code=303, background=task
            )

        return await run_in_threadpool(handle)

    @router.post("/report/{doc_id:int}/close")
    async def close(request: Request, session: SessionDep, doc_id: int) -> Response:
        require_write(request)
        fields = await posted(request, session, "report", "note", max_fields=4)

        def handle() -> Response:
            doc = own(doc_id)
            if not fields["report"].isdigit():
                raise StarletteHTTPException(status_code=404)
            closed = flow.close_report(
                doc.id,
                int(fields["report"]),
                session.user.username,
                " ".join(fields["note"].split()),
                utc_now(),
            )
            if not closed:
                raise StarletteHTTPException(status_code=404)
            ctx.note(request, session, "Gemeldeten Fehler erledigen", doc.path)
            return RedirectResponse(href(doc.parts) + "?msg=report-closed", status_code=303)

        return await run_in_threadpool(handle)

    @router.post("/vote/{doc_id:int}")
    async def vote(request: Request, session: SessionDep, doc_id: int) -> Response:
        """„War das hilfreich?“: eine Stimme je Person, auch mit der Rolle „Nur-Lesen“."""
        fields = await posted(request, session, "helpful", max_fields=3)

        def handle() -> Response:
            doc = own(doc_id)
            flow.vote(doc.id, session.user.id, fields["helpful"] == "1", utc_now())
            return RedirectResponse(href(doc.parts) + "?msg=voted", status_code=303)

        return await run_in_threadpool(handle)

    @router.post("/watch/{doc_id:int}")
    async def watch(request: Request, session: SessionDep, doc_id: int) -> Response:
        fields = await posted(request, session, "on", max_fields=3)

        def handle() -> Response:
            doc = own(doc_id)
            on = fields["on"] == "1"
            flow.watch(doc.id, session.user.id, on, utc_now())
            return RedirectResponse(
                href(doc.parts) + ("?msg=watching" if on else "?msg=unwatched"), status_code=303
            )

        return await run_in_threadpool(handle)

    return router
