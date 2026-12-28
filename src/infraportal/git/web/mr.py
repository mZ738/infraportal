"""Git: schlanke Merge Requests (seit 3.56.0).

Ein Merge Request bittet darum, einen Branch nach main zu übernehmen. Er hat Titel,
Beschreibung, Kommentare und den Zustand offen, gemergt oder geschlossen. Gemergt wird im Portal
nur ohne Konflikt: Haben main und der Branch dieselbe Datei unterschiedlich geändert, wird per git
zusammengeführt und gepusht; der Merge Request zeigt das. Ziel ist immer main; Freigaben,
Prüfer und Pipelines gibt es bewusst nicht.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from ...db import utc_now
from ...repository import Session
from ...ui.kit import SessionDep, posted
from ..repository import (
    MAX_MR_TEXT,
    MAX_MR_TITLE,
    MR_CLOSED,
    MR_MERGED,
    MR_OPEN,
    MergeRequest,
    RepoRow,
)
from ..store import (
    MAIN,
    ConflictError,
    MergeConflictError,
    NotFoundError,
    StoreError,
    TooLargeError,
    UnchangedError,
)
from . import readme
from .common import PREFIX, href
from .context import GitContext

STATES = (MR_OPEN, MR_MERGED, MR_CLOSED)
MAX_COMMITS = 100


def _title(raw: str) -> str:
    return " ".join(raw.split())[:MAX_MR_TITLE]


def _text(raw: str) -> str:
    return raw.replace("\r\n", "\n").strip()[:MAX_MR_TEXT]


def create_router(ctx: GitContext) -> APIRouter:
    router = APIRouter()
    store, repos = ctx.store, ctx.repos

    def mr_href(repo: RepoRow, number: int | None = None, msg: str = "") -> str:
        address = href(repo, "merge_requests" if number is None else f"merge_requests/{number}")
        return f"{address}?msg={msg}" if msg else address

    def writer(request: Request, session: Session, repo: RepoRow) -> dict[str, Any]:
        context = ctx.repo_context(request, session, repo)
        if not context["may_write"]:
            raise StarletteHTTPException(status_code=403)
        return context

    def found(repo: RepoRow, number: int) -> MergeRequest:
        result = repos.mr(repo.id, number)
        if result is None:
            raise StarletteHTTPException(status_code=404)
        return result

    def branch_heads(repo: RepoRow) -> dict[str, str]:
        return dict(store.branches(repo.id))

    # --- Liste und Anlegen ---------------------------------------------------------------

    @router.get("/r/{name}/merge_requests", response_class=HTMLResponse)
    def listing(request: Request, session: SessionDep, name: str, state: str = MR_OPEN) -> Response:
        repo = ctx.load(name)
        shown = state if state in STATES else None
        return ctx.render(
            request,
            "mrs.html",
            session,
            **ctx.repo_context(request, session, repo),
            mrs=repos.mrs(repo.id, shown),
            state=shown or "all",
            counts=repos.mr_counts(repo.id),
            candidates=[branch for branch in branch_heads(repo) if branch != MAIN],
        )

    def new_page(
        request: Request,
        session: Session,
        repo: RepoRow,
        context: dict[str, Any],
        values: dict[str, str],
        error: str = "",
    ) -> Response:
        heads = branch_heads(repo)
        head = heads.get(MAIN)
        source = values.get("source", "")
        apart = None
        if source in heads and source != MAIN and head:
            apart = store.divergence(repo.id, heads[source], head)
        return ctx.render(
            request,
            "mr_new.html",
            session,
            status_code=400 if error else 200,
            **context,
            branches=[branch for branch in heads if branch != MAIN],
            values=values,
            apart=apart,
            has_main=head is not None,
            error=error,
            max_title=MAX_MR_TITLE,
            max_text=MAX_MR_TEXT,
        )

    @router.get("/r/{name}/merge_requests/new", response_class=HTMLResponse)
    def new_form(request: Request, session: SessionDep, name: str, source: str = "") -> Response:
        repo = ctx.load(name)
        context = writer(request, session, repo)
        existing = repos.open_mr_for(repo.id, source) if source else None
        if existing is not None:
            return RedirectResponse(mr_href(repo, existing.number, "mr-exists"), status_code=303)
        info = store.commit(repo.id, source) if source in branch_heads(repo) else None
        values = {
            "source": source,
            "title": info.summary if info is not None else "",
            "description": "",
        }
        return new_page(request, session, repo, context, values)

    @router.post("/r/{name}/merge_requests/new")
    async def new(request: Request, session: SessionDep, name: str) -> Response:
        values = await posted(request, session, "source", "title", "description")

        def handle() -> Response:
            repo = ctx.load(name)
            context = writer(request, session, repo)
            source = values["source"].strip()
            title = _title(values["title"])
            heads = branch_heads(repo)
            if source == MAIN or source not in heads:
                return new_page(
                    request, session, repo, context, values, "Diesen Branch gibt es nicht."
                )
            if MAIN not in heads:
                return new_page(
                    request, session, repo, context, values, "Es gibt noch keinen Branch main."
                )
            if not title:
                return new_page(request, session, repo, context, values, "Der Titel fehlt.")
            existing = repos.open_mr_for(repo.id, source)
            if existing is not None:
                return RedirectResponse(
                    mr_href(repo, existing.number, "mr-exists"), status_code=303
                )
            user = session.user
            number = repos.create_mr(
                repo.id, source, title, _text(values["description"]), user.username, utc_now()
            )
            ctx.note(request, session, "Git: Merge Request anlegen", f"{repo.name} !{number}")
            ctx.inform(
                repo,
                user.id,
                f"Git: Merge Request !{number} in {repo.name}",
                f"{title} ({source} → main, {user.label})",
                f"{PREFIX}/r/{repo.name}/merge_requests/{number}",
            )
            return RedirectResponse(mr_href(repo, number, "mr-created"), status_code=303)

        return await run_in_threadpool(handle)

    # --- ein Merge Request ---------------------------------------------------------------

    def ranges(mr: MergeRequest, heads: dict[str, str]) -> tuple[str | None, str, str | None]:
        """(von, bis, ohne) für Änderungen und Stände; bis leer: nichts zu zeigen."""
        if mr.state == MR_MERGED and mr.merge_commit:
            merged = store.commit(mr.repo_id, mr.merge_commit)
            before = merged.parents[0] if merged and merged.parents else None
            return before, mr.merge_commit, before
        branch = heads.get(mr.source)
        if branch is None or MAIN not in heads:
            return None, "", None
        base = store.merge_base(mr.repo_id, heads[MAIN], branch)
        return base, branch, heads[MAIN]

    @router.get("/r/{name}/merge_requests/{number}", response_class=HTMLResponse)
    def detail(
        request: Request, session: SessionDep, name: str, number: int, tab: str = ""
    ) -> Response:
        repo = ctx.load(name)
        mr = found(repo, number)
        heads = branch_heads(repo)
        tab = tab if tab in ("commits", "changes") else ""
        status, conflicts = ("", ())
        if mr.state == MR_OPEN:
            status, conflicts = store.merge_status(repo.id, mr.source)
        old, new, exclude = ranges(mr, heads)
        commits, more, changes = [], False, []
        try:
            if new and tab == "commits":
                # Gemergt: die Stände des Branches, nicht der Merge-Stand selbst.
                tip = (mr.source_head or new) if mr.state == MR_MERGED else new
                commits, more = store.log_range(repo.id, tip, exclude, MAX_COMMITS)
            if new and tab == "changes":
                changes = store.changes(repo.id, old, new)
        except (NotFoundError, TooLargeError):
            commits, changes = [], []
        comments = [
            (comment, readme.render(comment.body, repo, (), None, ctx.linker(request)))
            for comment in repos.mr_comments(mr.id)
        ]
        return ctx.render(
            request,
            "mr.html",
            session,
            **ctx.repo_context(request, session, repo),
            mr=mr,
            tab=tab,
            status=status,
            conflicts=conflicts,
            branch_exists=mr.source in heads,
            head=heads.get(MAIN),
            source_head=heads.get(mr.source, mr.source_head),
            description_html=readme.render(mr.description, repo, (), None, ctx.linker(request))
            if mr.description
            else None,
            comments=comments,
            commits=commits,
            more=more,
            changes=changes,
            shown=bool(new),
            other_open=repos.open_mr_for(repo.id, mr.source) if mr.state == MR_CLOSED else None,
            max_text=MAX_MR_TEXT,
            main=MAIN,
        )

    @router.post("/r/{name}/merge_requests/{number}/comment")
    async def comment(request: Request, session: SessionDep, name: str, number: int) -> Response:
        values = await posted(request, session, "body")

        def handle() -> Response:
            repo = ctx.load(name)
            writer(request, session, repo)
            mr = found(repo, number)
            body = _text(values["body"])
            if not body:
                return RedirectResponse(mr_href(repo, number, "mr-empty"), status_code=303)
            user = session.user
            repos.add_mr_comment(mr.id, user.username, body, utc_now())
            ctx.note(request, session, "Git: Merge Request kommentieren", f"{repo.name} !{number}")
            ctx.inform(
                repo,
                user.id,
                f"Git: Kommentar zu !{number} in {repo.name}",
                f"{mr.title} ({user.label})",
                f"{PREFIX}/r/{repo.name}/merge_requests/{number}",
            )
            return RedirectResponse(
                f"{mr_href(repo, number, 'mr-commented')}#kommentare", status_code=303
            )

        return await run_in_threadpool(handle)

    @router.post("/r/{name}/merge_requests/{number}/merge")
    async def merge(request: Request, session: SessionDep, name: str, number: int) -> Response:
        values = await posted(request, session, "expected")

        def handle() -> Response:
            repo = ctx.load(name)
            writer(request, session, repo)
            mr = found(repo, number)
            if mr.state != MR_OPEN:
                return RedirectResponse(mr_href(repo, number, "mr-not-open"), status_code=303)
            message = f"Merge {mr.source} in main (!{number})\n\n{mr.title}"
            try:
                new, head = ctx.merge(
                    request, session, repo, mr.source, message, values["expected"]
                )
            except MergeConflictError:
                return RedirectResponse(mr_href(repo, number, "mr-conflict"), status_code=303)
            except ConflictError:
                return RedirectResponse(mr_href(repo, number, "conflict"), status_code=303)
            except UnchangedError:
                return RedirectResponse(mr_href(repo, number, "mr-contained"), status_code=303)
            except (NotFoundError, TooLargeError, StoreError):
                return RedirectResponse(mr_href(repo, number, "mr-failed"), status_code=303)
            repos.finish_mr(
                mr.id,
                MR_MERGED,
                session.user.username,
                utc_now(),
                source_head=head,
                merge_commit=new,
            )
            ctx.inform(
                repo,
                session.user.id,
                f"Git: Merge Request !{number} in {repo.name} gemergt",
                f"{mr.title} ({mr.source} → main, {session.user.label})",
                f"{PREFIX}/r/{repo.name}/merge_requests/{number}",
            )
            return RedirectResponse(mr_href(repo, number, "mr-merged"), status_code=303)

        return await run_in_threadpool(handle)

    @router.post("/r/{name}/merge_requests/{number}/close")
    async def close(request: Request, session: SessionDep, name: str, number: int) -> Response:
        await posted(request, session)

        def handle() -> Response:
            repo = ctx.load(name)
            writer(request, session, repo)
            mr = found(repo, number)
            head = branch_heads(repo).get(mr.source, "")
            if not repos.finish_mr(
                mr.id, MR_CLOSED, session.user.username, utc_now(), source_head=head
            ):
                return RedirectResponse(mr_href(repo, number, "mr-not-open"), status_code=303)
            ctx.note(request, session, "Git: Merge Request schließen", f"{repo.name} !{number}")
            ctx.inform(
                repo,
                session.user.id,
                f"Git: Merge Request !{number} in {repo.name} geschlossen",
                f"{mr.title} ({session.user.label})",
                f"{PREFIX}/r/{repo.name}/merge_requests/{number}",
            )
            return RedirectResponse(mr_href(repo, number, "mr-closed"), status_code=303)

        return await run_in_threadpool(handle)

    @router.post("/r/{name}/merge_requests/{number}/reopen")
    async def reopen(request: Request, session: SessionDep, name: str, number: int) -> Response:
        await posted(request, session)

        def handle() -> Response:
            repo = ctx.load(name)
            writer(request, session, repo)
            mr = found(repo, number)
            if mr.source not in branch_heads(repo):
                return RedirectResponse(mr_href(repo, number, "mr-missing"), status_code=303)
            other = repos.open_mr_for(repo.id, mr.source)
            if other is not None:
                return RedirectResponse(mr_href(repo, other.number, "mr-exists"), status_code=303)
            if not repos.finish_mr(mr.id, MR_OPEN, session.user.username, utc_now()):
                return RedirectResponse(mr_href(repo, number, "mr-not-open"), status_code=303)
            ctx.note(request, session, "Git: Merge Request wieder öffnen", f"{repo.name} !{number}")
            return RedirectResponse(mr_href(repo, number, "mr-reopened"), status_code=303)

        return await run_in_threadpool(handle)

    return router
