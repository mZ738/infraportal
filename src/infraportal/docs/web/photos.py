"""Dokumentation: Texterkennung an einem Bild anstoßen und den Text als Entwurf übernehmen."""

from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from ...db import utc_now
from ...ui.kit import SessionDep, posted, require_write
from ..repository import STATUS_DRAFT
from ..store import MARKDOWN_SUFFIX, NotFoundError, StoreError, check_name
from .common import href
from .context import DocsContext

DRAFT_SUFFIX = " (Text)"


def create_router(ctx: DocsContext) -> APIRouter:
    router = APIRouter()
    store = ctx.store

    def image(path: str) -> tuple[str, ...]:
        parts = ctx.locate(path)
        try:
            entry = store.entry(parts)
        except NotFoundError:
            raise StarletteHTTPException(status_code=404) from None
        if not entry.is_image:
            raise StarletteHTTPException(status_code=404)
        return parts

    @router.post("/ocr/{path:path}")
    async def recognize(request: Request, session: SessionDep, path: str) -> Response:
        """Liest den Text dieses Bildes jetzt, statt auf den stündlichen Lauf zu warten."""
        require_write(request)
        await posted(request, session, max_fields=2)

        def handle() -> Response:
            parts = image(path)
            if ctx.read_image is None:
                return RedirectResponse(href(parts) + "?msg=ocr_off", status_code=303)
            problem = ctx.read_image(parts)
            ctx.note(request, session, "Text aus Bild erkennen", "/".join(parts))
            return RedirectResponse(
                href(parts) + ("?msg=ocr_failed" if problem else "?msg=ocr_done"), status_code=303
            )

        return await run_in_threadpool(handle)

    @router.post("/ocr-draft/{path:path}")
    async def draft(request: Request, session: SessionDep, path: str) -> Response:
        """Legt neben dem Bild ein Dokument mit dem erkannten Text an und öffnet es."""
        require_write(request)
        await posted(request, session, max_fields=2)

        def handle() -> Response:
            parts = image(path)
            found = ctx.images.get("/".join(parts))
            if found is None or not found.text:
                return RedirectResponse(href(parts) + "?msg=ocr_empty", status_code=303)
            stem = parts[-1].rpartition(".")[0] or parts[-1]
            title = stem + DRAFT_SUFFIX
            text = f"# {title}\n\n![{stem}]({quote(parts[-1])})\n\n{found.text}\n"
            try:
                created = store.create(
                    parts[:-1], check_name(title + MARKDOWN_SUFFIX), session.user.username, text
                )
            except NotFoundError:
                raise StarletteHTTPException(status_code=404) from None
            except StoreError:
                return RedirectResponse(href(parts) + "?msg=ocr_exists", status_code=303)
            doc = ctx.record(session.user.username, created, "aus Foto übernommen")
            if doc is not None:
                today = ctx.today()
                ctx.review.assign(
                    [doc.id],
                    session.user.id,
                    ctx.review.proposal(parts[:-1], today),
                    by=session.user.username,
                    today=today,
                    now=utc_now(),
                )
                ctx.docs.set_status(doc.id, STATUS_DRAFT, utc_now())
            ctx.note(request, session, "Text aus Bild übernehmen", "/".join(created))
            return RedirectResponse(href(created, "edit") + "?msg=added", status_code=303)

        return await run_in_threadpool(handle)

    return router
