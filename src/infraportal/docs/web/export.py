"""Dokumentation: Notfall-Export eines Ordners als ZIP zum Herunterladen."""

from __future__ import annotations

import tempfile
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, RedirectResponse, Response
from starlette.background import BackgroundTask
from starlette.exceptions import HTTPException as StarletteHTTPException

from ...ui.kit import SessionDep
from ..export import ExportError, write_zip
from ..store import NotFoundError
from .common import href
from .context import DocsContext


def create_router(ctx: DocsContext) -> APIRouter:
    router = APIRouter()
    store = ctx.store

    @router.get("/export/{path:path}")
    def export(request: Request, session: SessionDep, path: str) -> Response:
        """Der Ordner mit allem darunter: Originale und je Dokument eine eigenständige Seite."""
        parts = ctx.locate(path)
        try:
            entry = store.entry(parts)
        except NotFoundError:
            raise StarletteHTTPException(status_code=404) from None
        if not entry.is_dir:
            raise StarletteHTTPException(status_code=404)
        ctx.sync(parts[0])
        with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as handle:
            target = Path(handle.name)
            try:
                write_zip(
                    store,
                    parts,
                    handle,
                    docs=ctx.docs.of_team(parts[0]),
                    hidden=ctx.docs.archived_paths(parts[0]),
                    stamp=ctx.stamp(),
                )
            except ExportError:
                failed = True
            except BaseException:
                handle.close()
                target.unlink(missing_ok=True)
                raise
            else:
                failed = False
        if failed:
            target.unlink(missing_ok=True)
            return RedirectResponse(href(parts) + "?msg=export_large", status_code=303)
        ctx.note(request, session, "Notfall-Export herunterladen", "/".join(parts))
        return FileResponse(
            target,
            media_type="application/zip",
            filename=f"Notfall-{parts[-1]}-{ctx.today().isoformat()}.zip",
            background=BackgroundTask(target.unlink, missing_ok=True),
        )

    return router
