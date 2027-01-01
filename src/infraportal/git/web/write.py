"""Git: ein Repository über das Portal ändern (Hochladen, Löschen, Wiederherstellen,
Beobachten, Einstellungen)."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException

from ... import edits, followups
from ...db import utc_now
from ...repository import Session
from ...security import tokens_equal
from ...ui.kit import SessionDep, posted, recorded
from ..repository import MAX_DESCRIPTION, RepoRow
from ..store import (
    MAX_DEPTH,
    ConflictError,
    NotFoundError,
    StoreError,
    UnchangedError,
    check_part,
)
from .common import (
    MAX_COMMENT,
    MAX_FOLDER_FILES,
    MAX_UPLOAD_FILES,
    PREFIX,
    back,
    href,
)
from .context import GitContext

logger = logging.getLogger("infraportal.git.web")


def _comment(raw: str) -> str:
    return " ".join(raw.split())[:MAX_COMMENT]


def _settings(repo: RepoRow) -> dict[str, str]:
    """Das Formular der Einstellungen mit dem gespeicherten Stand."""
    return {"description": repo.description, "archived": "1" if repo.archived else ""}


SETTINGS_TITLES: edits.Fields = {
    "description": "Beschreibung",
    "archived": edits.Field("Archiviert", {"1": "ja", "": "nein"}),
}


class TooDeepError(ValueError):
    """Der Pfad hat mehr Ebenen, als ein Repository hier tragen darf."""


def upload_paths(
    target: tuple[str, ...], uploads: list[tuple[str, bytes]], tree: bool
) -> tuple[list[tuple[tuple[str, ...], bytes]], int]:
    """Ziel jeder hochgeladenen Datei und die Zahl übersprungener Dateien.

    Ohne ``tree`` zählt nur der Dateiname: Der Browser nennt je nach System einen Pfad. Mit
    ``tree`` (Ordner hochladen, seit 3.56.0) bleibt der Pfad im gewählten Ordner erhalten;
    alles namens ``.git`` (etwa aus einem Klon) wird übersprungen, weil git so einen Pfad
    nicht aufnimmt. ValueError bei einem unerlaubten Namen."""
    files: list[tuple[tuple[str, ...], bytes]] = []
    skipped = 0
    for filename, data in uploads:
        given = [part for part in filename.replace("\\", "/").split("/") if part]
        if not given:
            raise ValueError("Der Name ist leer.")
        if not tree:
            given = given[-1:]
        elif any(part.casefold() == ".git" for part in given):
            # Auch eine Datei .git (Verweis eines Submoduls) gehört nicht ins Repository.
            skipped += 1
            continue
        path = (*target, *(check_part(part) for part in given))
        if len(path) > MAX_DEPTH:
            raise TooDeepError("Der Pfad ist zu tief.")
        files.append((path, data))
    return files, skipped


def create_router(ctx: GitContext) -> APIRouter:
    router = APIRouter()
    store, repos, max_bytes = ctx.store, ctx.repos, ctx.max_bytes

    @router.post("/r/{name}/upload")
    async def upload(request: Request, session: SessionDep, name: str) -> Response:
        # Die ganze Anfrage begrenzt install_security auf GIT_MAX_PUSH_MB; hier nur die Zahl.
        async with request.form(
            max_files=MAX_FOLDER_FILES + 1, max_fields=8, max_part_size=max_bytes + 1
        ) as form:
            token = form.get("csrf_token")
            if not tokens_equal(token if isinstance(token, str) else "", session.csrf_token):
                raise StarletteHTTPException(status_code=403)
            folder = form.get("folder")
            comment = form.get("comment")
            expected = form.get("expected")
            tree = form.get("tree") == "1"
            # Das Skript lässt .git schon im Browser weg (ein Klon hat dort Tausende Dateien)
            # und sagt nur, ob es etwas weggelassen hat.
            skipped_in_browser = tree and form.get("git_skipped") not in (None, "", "0")
            limit = MAX_FOLDER_FILES if tree else MAX_UPLOAD_FILES
            uploads: list[tuple[str, bytes]] = []
            too_many = False
            for item in form.getlist("files"):
                if not isinstance(item, UploadFile) or not item.filename:
                    continue
                if len(uploads) >= limit:
                    too_many = True
                    break
                uploads.append((item.filename, await item.read(max_bytes + 1)))
        folder_raw = folder if isinstance(folder, str) else ""
        comment_text = _comment(comment if isinstance(comment, str) else "")
        expected_head = (expected if isinstance(expected, str) else "") or None

        def handle() -> Response:
            repo = ctx.load(name)
            shown = ctx.locate(request.query_params.get("in", ""))
            if repo.archived:
                return back(repo, shown, "archived")
            if too_many:
                return back(repo, shown, "upload-many-folder" if tree else "upload-many")
            if not uploads:
                return back(repo, shown, "upload-none")
            if not comment_text:
                return back(repo, shown, "comment")
            if any(len(data) > max_bytes for _, data in uploads):
                return back(repo, shown, "upload-large")
            try:
                target = tuple(
                    check_part(part) for part in folder_raw.replace("\\", "/").split("/") if part
                )
                files, skipped = upload_paths(target, uploads, tree)
            except TooDeepError:
                return back(repo, shown, "upload-deep")
            except ValueError:
                return back(repo, shown, "upload-name")
            if not files:
                return back(repo, shown, "upload-none")
            try:
                ctx.save(
                    request, session, repo, files, comment_text, expected_head, "Git: Hochladen"
                )
            except ConflictError:
                return back(repo, shown, "conflict")
            except UnchangedError:
                return back(repo, shown, "same")
            except StoreError:
                return back(repo, shown, "upload-name")
            return back(
                repo, target, "uploaded-git" if skipped or skipped_in_browser else "uploaded"
            )

        return await run_in_threadpool(handle)

    @router.post("/r/{name}/delete")
    async def delete(request: Request, session: SessionDep, name: str) -> Response:
        values = await posted(request, session, "path", "comment", "expected")

        def handle() -> Response:
            repo = ctx.load(name)
            parts = ctx.locate(values["path"])
            comment = _comment(values["comment"])
            if not parts:
                raise StarletteHTTPException(status_code=404)
            if repo.archived:
                return back(repo, parts, "archived", "blob")
            if not comment:
                return back(repo, parts, "comment", "blob")
            try:
                ctx.save(
                    request,
                    session,
                    repo,
                    [(parts, None)],
                    comment,
                    values["expected"] or None,
                    "Git: Datei löschen",
                )
            except ConflictError:
                return back(repo, parts, "conflict", "blob")
            except (NotFoundError, UnchangedError):
                return back(repo, parts[:-1], "gone")
            return back(repo, parts[:-1], "deleted")

        return await run_in_threadpool(handle)

    @router.post("/r/{name}/restore")
    async def restore(request: Request, session: SessionDep, name: str) -> Response:
        values = await posted(request, session, "path", "at", "comment", "expected")

        def handle() -> Response:
            repo = ctx.load(name)
            parts = ctx.locate(values["path"])
            if not parts:
                raise StarletteHTTPException(status_code=404)
            if repo.archived:
                return back(repo, parts, "archived", "blob")
            try:
                if store.is_dir(repo.id, parts, values["at"] or None):
                    raise StarletteHTTPException(status_code=404)
                content = store.read(repo.id, parts, values["at"] or None)
            except NotFoundError:
                raise StarletteHTTPException(status_code=404) from None
            comment = _comment(values["comment"]) or (
                f"{parts[-1]}: Stand {values['at'][:8]} wiederhergestellt"
            )
            try:
                ctx.save(
                    request,
                    session,
                    repo,
                    [(parts, content.data)],
                    comment,
                    values["expected"] or None,
                    "Git: Stand wiederherstellen",
                )
            except ConflictError:
                return back(repo, parts, "conflict", "blob")
            except UnchangedError:
                return back(repo, parts, "same", "blob")
            return back(repo, parts, "restored", "blob")

        return await run_in_threadpool(handle)

    @router.post("/r/{name}/watch")
    async def watch(request: Request, session: SessionDep, name: str) -> Response:
        values = await posted(request, session, "on")

        def handle() -> Response:
            repo = ctx.load(name)
            on = values["on"] == "1"
            repos.watch(repo.id, session.user.id, on, utc_now())
            return RedirectResponse(
                href(repo) + ("?msg=watching" if on else "?msg=unwatched"), status_code=303
            )

        return await run_in_threadpool(handle)

    def settings_page(
        request: Request,
        session: Session,
        repo: RepoRow,
        values: dict[str, str],
        error: edits.EditConflictError | None = None,
    ) -> Response:
        context = ctx.repo_context(request, session, repo)
        if not (context["may_lead"] or context["may_remove"]):
            raise StarletteHTTPException(status_code=403)
        followup = (
            followups.preview(ctx.followups, request, ctx.gone(repo))
            if context["may_remove"]
            else None
        )
        return ctx.render(
            request,
            "settings.html",
            session,
            followup=followup,
            values=values,
            error=error,
            status_code=error.status_code if error else 200,
            **context,
        )

    @router.get("/r/{name}/settings", response_class=HTMLResponse)
    def show_settings(request: Request, session: SessionDep, name: str) -> Response:
        """Einstellungen und Löschen."""
        repo = ctx.load(name)
        return settings_page(request, session, repo, edits.marked(_settings(repo)))

    @router.post("/r/{name}/settings")
    async def repo_settings(request: Request, session: SessionDep, name: str) -> Response:
        values = await posted(request, session, "description", "archived", edits.SEEN)

        def handle() -> Response:
            repo = ctx.load(name)
            if not session.user.leads(repo.team):
                raise StarletteHTTPException(status_code=403)
            description = " ".join(values["description"].split())[:MAX_DESCRIPTION]
            archived = values["archived"] == "1"
            try:
                with edits.guard(
                    ctx.database,
                    f"git/{repo.id}",
                    lambda: _settings(ctx.load(name)),
                    values,
                    SETTINGS_TITLES,
                    session,
                ):
                    repo = ctx.load(name)
                    repos.set_description(repo.id, description)
                    if archived != repo.archived:
                        repos.set_archived(repo.id, archived, utc_now())
            except edits.EditConflictError as exc:
                return settings_page(request, session, ctx.load(name), exc.values, exc)
            if archived != repo.archived:
                action = "Git: Repository archivieren" if archived else "Git: Archivierung aufheben"
                ctx.note(request, session, action, repo.name)
            else:
                ctx.note(request, session, "Git: Repository einstellen", repo.name)
            return RedirectResponse(href(repo, "settings") + "?msg=settings", status_code=303)

        return await run_in_threadpool(handle)

    @router.post("/r/{name}/remove")
    async def remove(request: Request, session: SessionDep, name: str) -> Response:
        """Endgültig löschen: nur Admins, nur archivierte, mit dem Namen als Bestätigung."""
        values = await posted(request, session, "confirm")

        def handle() -> Response:
            repo = ctx.load(name)
            if not session.user.is_admin:
                raise StarletteHTTPException(status_code=403)
            if not repo.archived:
                return RedirectResponse(
                    href(repo, "settings") + "?msg=remove-active", status_code=303
                )
            if values["confirm"].strip().lower() != repo.name:
                return RedirectResponse(
                    href(repo, "settings") + "?msg=remove-name", status_code=303
                )
            head = store.head(repo.id) or "leer"
            # Vorher lesen: Mit dem Repository verschwinden seine Merge Requests.
            gone = ctx.gone(repo)
            rest = store.discard(repo.id, utc_now().strftime("%Y%m%d-%H%M%S"))
            action = "Git: Repository löschen"
            target = f"{repo.name} ({repo.team}), letzter Stand {head[:8]}"
            # Seit 3.71.0: der Eintrag in der Transaktion, die den Eintrag des Repositorys
            # löscht. Den Ordner hat store.discard schon beiseitegelegt, wie bisher davor.
            with recorded(ctx.note, request, session, action, target) as entry:
                repos.remove(repo.id)
            if entry.written:
                # Die Zeile, die sonst ctx.note schreibt.
                logger.info("%s: %s von %s", action, target, session.user.username)
            if rest.exists():
                logger.error("Git: Rest eines gelöschten Repositorys bleibt in %s", rest.name)
            return RedirectResponse(
                f"{PREFIX}/?archived=1&msg=removed",
                status_code=303,
                background=followups.after_delete(ctx.followups, request, gone),
            )

        return await run_in_threadpool(handle)

    return router
