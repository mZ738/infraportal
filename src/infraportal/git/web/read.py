"""Git: ein Repository lesen (Ordner, Datei, Herunterladen, Verlauf, Vergleich)."""

from __future__ import annotations

import tempfile
from collections.abc import Iterator
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response, StreamingResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from ... import followups
from ...repository import Session
from ...ui.kit import SessionDep
from ..repository import RepoRow
from ..store import MAIN, MAX_BLAME_STEPS, MAX_FIND_HITS, NotFoundError, TooLargeError
from . import edit, readme
from .common import HISTORY_PER_PAGE, back, href
from .context import GitContext


def _at(request: Request) -> str | None:
    """Früherer Stand (Kennung) oder Branch (Name); main heißt: kein ``at``."""
    value = request.query_params.get("at") or None
    return None if value == MAIN else value


def create_router(ctx: GitContext) -> APIRouter:
    router = APIRouter()
    store, repos = ctx.store, ctx.repos

    def where(repo: RepoRow, at: str | None) -> dict[str, Any]:
        """Welcher Branch gezeigt wird (seit 3.56.0): ``branch`` ist None für main und für
        einen früheren Stand, sonst der Name."""
        names = [branch for branch, _ in store.branches(repo.id)]
        return {"branch": at if at in names else None, "branch_names": names}

    def tree_page(request: Request, session: Session, name: str, raw: str) -> Response:
        repo = ctx.load(name)
        parts = ctx.locate(raw)
        at = _at(request)
        try:
            entries = store.tree(repo.id, parts, at)
            shown = store.commit(repo.id, at)
            last = store.last_changes(repo.id, parts, at)
            found = readme.pick(entries)
            content = store.read(repo.id, found.parts, at) if found else None
        except NotFoundError:
            raise StarletteHTTPException(status_code=404) from None
        readme_file, readme_html, readme_plain = None, None, ""
        if found is not None and content is not None and content.is_text:
            readme_file = found
            if readme.is_markdown(found):
                readme_html = readme.render(content.text, repo, parts, at)
            else:
                readme_plain = content.text
        add = request.query_params.get("add", "")
        place = where(repo, at)
        ahead = None
        head = store.head(repo.id)
        if place["branch"] and shown is not None and head is not None:
            ahead = store.divergence(repo.id, shown.id, head)
        return ctx.render(
            request,
            "repo.html",
            session,
            **ctx.repo_context(request, session, repo),
            parts=parts,
            at=at,
            entries=entries,
            shown=shown,
            last=last,
            readme=readme_file,
            readme_html=readme_html,
            readme_plain=readme_plain,
            add=add if add in ("files", "folder") else "",
            **place,
            ahead=ahead,
            watching=repos.watching(repo.id, session.user.id),
            size=store.size(repo.id) if not parts else 0,
        )

    @router.get("/r/{name}/", response_class=HTMLResponse)
    def repo_root(request: Request, session: SessionDep, name: str) -> Response:
        return tree_page(request, session, name, "")

    @router.get("/r/{name}/tree/{path:path}", response_class=HTMLResponse)
    def repo_tree(request: Request, session: SessionDep, name: str, path: str) -> Response:
        return tree_page(request, session, name, path)

    @router.get("/r/{name}/blob/{path:path}", response_class=HTMLResponse)
    def blob(request: Request, session: SessionDep, name: str, path: str) -> Response:
        repo = ctx.load(name)
        parts = ctx.locate(path)
        at = _at(request)
        try:
            if store.is_dir(repo.id, parts, at):
                return RedirectResponse(href(repo, "tree", parts, at), status_code=303)
            content = store.read(repo.id, parts, at)
            last, _ = store.log(repo.id, parts=parts, at=at, limit=1)
        except NotFoundError:
            raise StarletteHTTPException(status_code=404) from None
        # Markdown erscheint gerendert (seit 3.56.0); ?plain=1 zeigt den Quelltext.
        markdown = content.is_text and parts[-1].casefold().endswith((".md", ".markdown"))
        rendered = None
        if markdown and request.query_params.get("plain") != "1":
            rendered = readme.render(content.text, repo, parts[:-1], at)
        return ctx.render(
            request,
            "blob.html",
            session,
            **ctx.repo_context(request, session, repo),
            parts=parts,
            at=at,
            content=content,
            **where(repo, at),
            lines=content.text.splitlines() if content.is_text else [],
            last=last[0] if last else None,
            head=store.head(repo.id),
            rendered=rendered,
            markdown=markdown,
            editable=edit.editable(content.data) is not None,
            file_id=ctx.files.number(repo.id, parts) if at is None else None,
        )

    @router.get("/files/{file_id:int}")
    def file_by_number(session: SessionDep, file_id: int) -> Response:
        """Die feste Adresse einer Datei (``#git/files/12``): führt zu ihrem heutigen Pfad auf
        main, bei einer gelöschten Datei zu ihrem Verlauf."""
        row = ctx.files.get(file_id)
        if row is None:
            raise StarletteHTTPException(status_code=404)
        repo = ctx.load(row.repo)
        if row.gone:
            return RedirectResponse(
                f"{href(repo, 'history')}?path={quote(row.path, safe='/')}&msg=file-gone",
                status_code=307,
            )
        return RedirectResponse(href(repo, "blob", row.parts), status_code=307)

    @router.get("/r/{name}/blame/{path:path}", response_class=HTMLResponse)
    def blame(request: Request, session: SessionDep, name: str, path: str) -> Response:
        """Wer welche Zeile zuletzt geändert hat (seit 3.56.0)."""
        repo = ctx.load(name)
        parts = ctx.locate(path)
        at = _at(request)
        try:
            found = store.blame(repo.id, parts, at)
        except NotFoundError:
            raise StarletteHTTPException(status_code=404) from None
        # Aufeinanderfolgende Zeilen desselben Stands bilden einen Block.
        blocks: list[tuple[object, list[tuple[int, str]]]] = []
        for number, (info, line) in enumerate(found or [], start=1):
            if blocks and blocks[-1][0] is info:
                blocks[-1][1].append((number, line))
            else:
                blocks.append((info, [(number, line)]))
        return ctx.render(
            request,
            "blame.html",
            session,
            **ctx.repo_context(request, session, repo),
            **where(repo, at),
            parts=parts,
            at=at,
            blocks=blocks,
            refused=found is None,
            max_steps=MAX_BLAME_STEPS,
        )

    @router.get("/r/{name}/find", response_class=HTMLResponse)
    def find(request: Request, session: SessionDep, name: str, q: str = "") -> Response:
        """Dateien nach Pfad oder Inhalt suchen (seit 3.56.0)."""
        repo = ctx.load(name)
        at = _at(request)
        query = " ".join(q.split())[:200]
        text = request.query_params.get("text") == "1"
        try:
            hits, cut = store.find(repo.id, query, at, text=text) if query else ([], False)
        except NotFoundError:
            raise StarletteHTTPException(status_code=404) from None
        return ctx.render(
            request,
            "find.html",
            session,
            **ctx.repo_context(request, session, repo),
            **where(repo, at),
            parts=(),
            at=at,
            query=query,
            text=text,
            hits=hits,
            cut=cut,
            max_hits=MAX_FIND_HITS,
        )

    @router.get("/r/{name}/raw/{path:path}")
    def raw(request: Request, session: SessionDep, name: str, path: str) -> Response:
        repo = ctx.load(name)
        parts = ctx.locate(path)
        try:
            content = store.read(repo.id, parts, _at(request))
        except NotFoundError:
            raise StarletteHTTPException(status_code=404) from None
        filename = quote(parts[-1], safe="")
        # Immer als Download und nie als Seite: Ein Repository kann HTML und Skripte enthalten.
        return Response(
            content.data,
            media_type="application/octet-stream",
            headers={
                "Content-Disposition": f"attachment; filename*=UTF-8''{filename}",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @router.get("/r/{name}/zip")
    def zip_download(request: Request, session: SessionDep, name: str, path: str = "") -> Response:
        repo = ctx.load(name)
        parts = ctx.locate(path)
        spool = tempfile.SpooledTemporaryFile(max_size=16 * 1024 * 1024)  # noqa: SIM115
        try:
            store.write_zip(repo.id, parts, _at(request), spool)
        except TooLargeError:
            spool.close()
            return back(repo, parts, "zip-large")
        except NotFoundError:
            spool.close()
            raise StarletteHTTPException(status_code=404) from None
        spool.seek(0)

        def chunks() -> Iterator[bytes]:
            try:
                while True:
                    chunk = spool.read(256 * 1024)
                    if not chunk:
                        return
                    yield chunk
            finally:
                spool.close()

        label = quote("-".join((repo.name, *parts)) + ".zip", safe="")
        return StreamingResponse(
            chunks(),
            media_type="application/zip",
            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{label}"},
        )

    @router.get("/r/{name}/history", response_class=HTMLResponse)
    def history(
        request: Request, session: SessionDep, name: str, path: str = "", page: int = 1
    ) -> Response:
        repo = ctx.load(name)
        parts = ctx.locate(path)
        page = max(1, min(page, 10000))
        at = _at(request)
        try:
            commits, more = store.log(
                repo.id,
                parts=parts,
                at=at,
                offset=(page - 1) * HISTORY_PER_PAGE,
                limit=HISTORY_PER_PAGE,
            )
        except NotFoundError:
            raise StarletteHTTPException(status_code=404) from None
        pushes = repos.pushes(repo.id, 500)
        return ctx.render(
            request,
            "history.html",
            session,
            **ctx.repo_context(request, session, repo),
            parts=parts,
            at=at,
            **where(repo, at),
            commits=commits,
            page=page,
            more=more,
            # Neueste zuerst gelesen: Es bleibt, wer den Stand zuerst gebracht hat.
            brought={push.new: push for push in pushes if push.new},
            overwritten=[push for push in pushes if push.forced or not push.new][:20],
        )

    def changes_page(
        request: Request, session: Session, repo: RepoRow, old: str | None, new: str
    ) -> Response:
        try:
            target = store.commit(repo.id, new)
            base = store.commit(repo.id, old) if old else None
            changes = store.changes(repo.id, old, new)
        except NotFoundError:
            raise StarletteHTTPException(status_code=404) from None
        return ctx.render(
            request,
            "commit.html",
            session,
            **ctx.repo_context(request, session, repo),
            target=target,
            base=base,
            compare=old is not None and (target is None or old not in target.parents),
            changes=changes,
        )

    @router.get("/r/{name}/commit/{sha}", response_class=HTMLResponse)
    def commit(request: Request, session: SessionDep, name: str, sha: str) -> Response:
        repo = ctx.load(name)
        try:
            found = store.commit(repo.id, sha)
        except NotFoundError:
            raise StarletteHTTPException(status_code=404) from None
        if found is None:
            raise StarletteHTTPException(status_code=404)
        return changes_page(
            request, session, repo, found.parents[0] if found.parents else None, sha
        )

    @router.get("/r/{name}/branches", response_class=HTMLResponse)
    def branches_page(request: Request, session: SessionDep, name: str) -> Response:
        """Alle Branches mit letztem Stand und Abstand zu main (seit 3.56.0)."""
        repo = ctx.load(name)
        head = store.head(repo.id)
        rows = []
        for branch, sha in store.branches(repo.id):
            info = store.commit(repo.id, sha)
            apart = store.divergence(repo.id, sha, head) if head and branch != MAIN else None
            rows.append((branch, info, apart))
        return ctx.render(
            request,
            "branches.html",
            session,
            **ctx.repo_context(request, session, repo),
            rows=rows,
            # Seit 3.56.0: je Branch der offene Merge Request, falls es einen gibt.
            open_mrs={found.source: found.number for found in repos.mrs(repo.id)},
            head=head,
            main=MAIN,
        )

    @router.get("/r/{name}/tasks", response_class=HTMLResponse)
    def tasks_page(request: Request, session: SessionDep, name: str) -> Response:
        """Aufgaben, die auf das Repository verweisen, und eine neue anlegen (seit 3.56.0)."""
        repo = ctx.load(name)
        context = ctx.repo_context(request, session, repo)
        if not context["tasks_tab"]:
            raise StarletteHTTPException(status_code=404)
        return ctx.render(request, "tasks.html", session, **context)

    @router.get("/r/{name}/settings", response_class=HTMLResponse)
    def settings_page(request: Request, session: SessionDep, name: str) -> Response:
        """Einstellungen und Löschen (seit 3.56.0 eigene Seite, vorher unter der Dateiliste)."""
        repo = ctx.load(name)
        context = ctx.repo_context(request, session, repo)
        if not (context["may_lead"] or context["may_remove"]):
            raise StarletteHTTPException(status_code=403)
        followup = (
            followups.preview(ctx.followups, request, ctx.gone(repo))
            if context["may_remove"]
            else None
        )
        return ctx.render(request, "settings.html", session, followup=followup, **context)

    @router.get("/r/{name}/compare", response_class=HTMLResponse)
    def compare(
        request: Request, session: SessionDep, name: str, a: str = "", b: str = ""
    ) -> Response:
        repo = ctx.load(name)
        if not a or not b:
            return RedirectResponse(href(repo, "history"), status_code=303)
        return changes_page(request, session, repo, a, b)

    return router
