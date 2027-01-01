"""Dokumentation: Angaben am Dokument (Schlagwörter, Archiv), Listen quer zu den Ordnern, Ordner
anlegen und Einstellungen eines Ordners."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from ... import edits, teamscope
from ...db import utc_now
from ...ui.kit import SessionDep, posted, require_write
from ..repository import (
    MAX_TAG_LENGTH,
    STATUS_TITLES,
    Doc,
    FolderSettings,
    SearchQuery,
    clean_tags,
)
from ..store import StoreError
from .common import folder_values, href, tag_values
from .context import DocsContext

MAX_TERMS = 8
KIND_PHOTO = "foto"
KINDS = {
    "md": "Markdown",
    "docx": "Word",
    "doc": "Word (alt)",
    "pdf": "PDF",
    KIND_PHOTO: "Foto (erkannter Text)",
}


def create_router(ctx: DocsContext) -> APIRouter:
    router = APIRouter()
    store = ctx.store
    docs = ctx.docs

    def own(doc_id: int) -> Doc:
        doc = docs.get(doc_id)
        if doc is None or doc.missing_since is not None or not teamscope.allows(doc.team):
            raise StarletteHTTPException(status_code=404)
        return doc

    @router.get("/list")
    def listing(
        request: Request, session: SessionDep, tag: str = "", archived: str = ""
    ) -> Response:
        """Dokumente quer zu den Ordnern: mit einem Schlagwort oder aus dem Archiv."""
        for team in ctx.teams():
            ctx.sync(team)
        wanted = " ".join(tag.split())[:MAX_TAG_LENGTH]
        tagged = docs.tagged(wanted) if wanted else []
        items = docs.archived() if archived else tagged
        return ctx.render(
            request,
            "list.html",
            session,
            items=items,
            tag=wanted,
            archived=bool(archived),
            tags=docs.tags(),
        )

    @router.get("/search")
    def search(
        request: Request,
        session: SessionDep,
        q: str = "",
        team: str = "",
        status: str = "",
        kind: str = "",
        tag: str = "",
        owner: str = "",
        archived: str = "",
    ) -> Response:
        """Suche im Text, im Namen und in den Schlagwörtern, mit Filtern."""
        teams = ctx.teams()
        for name in teams:
            ctx.sync(name)
        query = SearchQuery(
            terms=tuple(q.split())[:MAX_TERMS],
            team=next((name for name in teams if name.casefold() == team.casefold()), ""),
            status=status if status in STATUS_TITLES else "",
            kind=kind if kind in KINDS else "",
            tag=" ".join(tag.split())[:MAX_TAG_LENGTH],
            owner_id=int(owner) if owner.isdigit() else None,
            archived=bool(archived),
        )
        return ctx.render(
            request,
            "search.html",
            session,
            q=" ".join(query.terms),
            query=query,
            hits=[] if query.empty or query.kind == KIND_PHOTO else docs.search(query),
            photos=(
                ctx.images.search(query.terms, query.team)
                if query.kind in ("", KIND_PHOTO)
                and not (query.status or query.tag or query.owner_id is not None)
                else []
            ),
            teams=teams,
            kinds=KINDS,
            tags=docs.tags(),
            people=ctx.people(query.team) if query.team else [],
            problems=len(docs.text_problems()),
        )

    @router.post("/tags/{doc_id:int}")
    async def tags(request: Request, session: SessionDep, doc_id: int) -> Response:
        require_write(request)
        fields = await posted(request, session, "tags", edits.SEEN, max_fields=3)

        def handle() -> Response:
            doc = own(doc_id)
            chosen = clean_tags(fields["tags"])
            try:
                with edits.guard(
                    ctx.database,
                    f"docs/tags/{doc.id}",
                    lambda: tag_values(own(doc_id)),
                    fields,
                    {"tags": "Schlagwörter"},
                    session,
                ):
                    docs.set_tags(doc.id, chosen, utc_now())
            except edits.EditConflictError:
                return RedirectResponse(href(doc.parts) + "?msg=tags-changed", status_code=303)
            ctx.note(
                request,
                session,
                "Schlagwörter setzen",
                f"{doc.path}: {', '.join(chosen) or 'keine'}",
            )
            return RedirectResponse(href(doc.parts) + "?msg=tags", status_code=303)

        return await run_in_threadpool(handle)

    @router.post("/archive/{doc_id:int}")
    async def archive(request: Request, session: SessionDep, doc_id: int) -> Response:
        require_write(request)
        fields = await posted(request, session, "on", max_fields=3)

        def handle() -> Response:
            doc = own(doc_id)
            on = fields["on"] == "1"
            docs.set_archived(doc.id, on, utc_now())
            ctx.note(
                request,
                session,
                "Dokument archivieren" if on else "Dokument aus dem Archiv holen",
                doc.path,
            )
            return RedirectResponse(
                href(doc.parts) + ("?msg=archived" if on else "?msg=unarchived"), status_code=303
            )

        return await run_in_threadpool(handle)

    @router.post("/folder")
    async def folder(request: Request, session: SessionDep) -> Response:
        require_write(request)
        fields = await posted(request, session, "parent", "name", max_fields=4)

        def handle() -> Response:
            parent = ctx.locate(fields["parent"])
            try:
                parts = store.make_folder(parent, fields["name"])
            except StoreError:
                return RedirectResponse(href(parent) + "?msg=folder-bad", status_code=303)
            ctx.note(request, session, "Ordner anlegen", "/".join(parts))
            return RedirectResponse(href(parts) + "?msg=folder", status_code=303)

        return await run_in_threadpool(handle)

    @router.post("/settings")
    async def settings(request: Request, session: SessionDep) -> Response:
        """Einstellungen eines Ordners: nur die Leitung des Sachgebiets und Admins."""
        fields = await posted(
            request,
            session,
            "path",
            "template",
            "review_months",
            "approval",
            edits.SEEN,
            max_fields=6,
        )

        def handle() -> Response:
            parts = ctx.locate(fields["path"])
            if not session.user.leads(parts[0]):
                raise StarletteHTTPException(status_code=403)
            try:
                if not store.entry(parts).is_dir:
                    raise StarletteHTTPException(status_code=404)
            except StoreError:
                raise StarletteHTTPException(status_code=404) from None
            template = fields["template"]
            if template and template not in {item.rel for item in store.templates(parts[0])}:
                raise StarletteHTTPException(status_code=422)
            months_raw = fields["review_months"].strip()
            if months_raw and not (months_raw.isdigit() and 1 <= int(months_raw) <= 60):
                raise StarletteHTTPException(status_code=422)
            approval = {"1": True, "0": False}.get(fields["approval"])
            chosen = FolderSettings(template, int(months_raw) if months_raw else None, approval)
            try:
                with edits.guard(
                    ctx.database,
                    f"docs/folder/{'/'.join(parts)}",
                    lambda: folder_values(docs.own_folder_settings(parts)),
                    fields,
                    {
                        "template": "Vorlage für neue Dokumente",
                        "review_months": "Prüfung alle … Monate",
                        "approval": "Änderungen gibt die Leitung frei",
                    },
                    session,
                ):
                    docs.set_folder(parts, chosen, session.user.username, utc_now())
            except edits.EditConflictError:
                return RedirectResponse(href(parts) + "?msg=settings-changed", status_code=303)
            ctx.note(
                request,
                session,
                "Ordner einstellen",
                f"{'/'.join(parts)}: Vorlage {template or 'wie darüber'}, Prüfung alle"
                f" {months_raw or 'wie darüber'} Monate, Freigabe"
                f" {'wie darüber' if approval is None else ('ja' if approval else 'nein')}",
            )
            return RedirectResponse(href(parts) + "?msg=settings", status_code=303)

        return await run_in_threadpool(handle)

    return router
