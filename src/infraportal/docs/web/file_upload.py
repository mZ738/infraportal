"""Dokumentation: Dateien jeder Art in einen Ordner hochladen (Ordnerseite, „Dateien hochladen“).

Eine hochgeladene Datei liegt danach auf der Freigabe wie jede andere: Word, PDF und Markdown
werden Dokumente mit Nummer, wer hochlädt, ist zuständig. Nichts wird überschrieben; ein
vorhandener Name bekommt eine Nummer. Gezeigt wird eine Datei nur, wenn sie ein Bild ist;
alles andere lädt der Browser herunter (``/raw``)."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse, Response
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException

from ...db import utc_now
from ...security import tokens_equal
from ...ui.kit import SessionDep, require_write
from ..repository import is_document
from ..store import MAX_UPLOAD_BYTES, NotFoundError, StoreError, upload_name
from .common import href
from .context import DocsContext

MAX_FILES = 20
"""So viele Dateien nimmt ein Hochladen höchstens an."""


def create_router(ctx: DocsContext) -> APIRouter:
    router = APIRouter()
    store = ctx.store

    @router.post("/upload-file/{path:path}")
    async def upload(request: Request, session: SessionDep, path: str) -> Response:
        require_write(request)
        received: list[tuple[str, bytes]] = []
        async with request.form(max_files=MAX_FILES, max_fields=MAX_FILES + 4) as form:
            token = form.get("csrf_token")
            if not tokens_equal(token if isinstance(token, str) else "", session.csrf_token):
                raise StarletteHTTPException(status_code=403)
            for item in form.getlist("files"):
                if isinstance(item, UploadFile) and item.filename:
                    received.append((item.filename, await item.read(MAX_UPLOAD_BYTES + 1)))

        def handle() -> Response:
            folder = ctx.locate(path)
            try:
                if not folder or not store.entry(folder).is_dir:
                    raise StarletteHTTPException(status_code=404)
            except NotFoundError:
                raise StarletteHTTPException(status_code=404) from None
            back = href(folder)
            if not received:
                return RedirectResponse(back + "?msg=upload-none", status_code=303)
            stored: list[tuple[str, ...]] = []
            failed = 0
            for name, data in received:
                try:
                    if len(data) > MAX_UPLOAD_BYTES:
                        raise StoreError("zu groß")
                    stored.append(store.add_file(folder, upload_name(name), data))
                except StoreError:
                    failed += 1
            for parts in stored:
                ctx.note(request, session, "Datei hochladen", "/".join(parts))
            if any(is_document(parts[-1]) for parts in stored):
                ctx.sync(folder[0], force=True)
                today = ctx.today()
                ids = [
                    doc.id
                    for parts in stored
                    if (doc := ctx.docs.by_path("/".join(parts))) is not None
                ]
                if ids:
                    # Wer hochlädt, ist zuständig, wie beim Anlegen im Portal.
                    ctx.review.assign(
                        ids,
                        session.user.id,
                        ctx.review.proposal(folder, today),
                        by=session.user.username,
                        today=today,
                        now=utc_now(),
                    )
            if failed:
                key = "upload-partial" if stored else "upload-failed"
                return RedirectResponse(back + f"?msg={key}", status_code=303)
            return RedirectResponse(back + "?msg=uploaded", status_code=303)

        return await run_in_threadpool(handle)

    return router
