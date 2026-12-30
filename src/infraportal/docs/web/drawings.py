"""Dokumentation: Zeichnungen (draw.io) im Editor anlegen und ändern."""

from __future__ import annotations

import base64
import contextlib
from collections.abc import Callable
from urllib.parse import unquote

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException

from ...db import utc_now
from ...drawio import DRAWING_SUFFIX, is_drawing
from ...security import tokens_equal
from ...ui.kit import SessionDep, form_str, require_write
from ..drawing_text import drawing_text
from ..ocr import Recognized
from ..store import (
    MAX_IMAGE_BYTES,
    ConflictError,
    NotFoundError,
    StoreError,
    clean,
    digest_of,
    image_name,
)
from .context import DocsContext
from .image_upload import IMAGES_FOLDER, problem, relative, snippet

NeedsApproval = Callable[[tuple[str, ...], SessionDep], bool]


def create_router(ctx: DocsContext, needs_approval: NeedsApproval) -> APIRouter:
    router = APIRouter()
    store = ctx.store

    def document(path: str) -> tuple[str, ...]:
        parts = ctx.locate(path)
        if len(parts) < 2 or not parts[-1].lower().endswith(".md"):
            raise StarletteHTTPException(status_code=404)
        return parts

    def drawing(parts: tuple[str, ...], src: str) -> tuple[str, ...]:
        """Die Zeichnung, auf die ``src`` im Dokument zeigt; nur im selben Team."""
        steps = [] if src.startswith("/") else list(parts[:-1])
        for step in unquote(src).strip("/").split("/"):
            if step == "..":
                if not steps:
                    raise NotFoundError("Die Zeichnung gibt es nicht.")
                steps.pop()
            elif step not in ("", "."):
                steps.append(step)
        found = clean("/".join(steps))
        if (
            len(found) < 2
            or found[0] != parts[0]
            or not found[-1].lower().endswith(DRAWING_SUFFIX)
            or store.entry(found).is_dir
        ):
            raise NotFoundError("Die Zeichnung gibt es nicht.")
        return found

    def keep_text(target: tuple[str, ...], data: bytes) -> None:
        """Die Beschriftungen gleich für die Suche ablegen, nicht erst im stündlichen Lauf."""
        text = drawing_text(data)
        if text:
            entry = store.entry(target)
            ctx.images.put(
                target[0], entry.rel, entry.size, entry.modified, Recognized(text), utc_now()
            )

    @router.get("/drawing/{path:path}")
    def load(request: Request, session: SessionDep, path: str, src: str = "") -> JSONResponse:
        """Eine Zeichnung zum Öffnen: Bild als data-Adresse und Prüfsumme des Stands."""
        require_write(request)
        parts = document(path)
        try:
            target = drawing(parts, src)
            if store.entry(target).size > MAX_IMAGE_BYTES:
                return problem(413, "Die Zeichnung ist zu groß.")
            with store.open_file(target) as handle:
                data = handle.read(MAX_IMAGE_BYTES + 1)
        except (NotFoundError, OSError):
            return problem(404, "Die Zeichnung gibt es nicht mehr.")
        if not is_drawing(data):
            return problem(422, "In diesem Bild steckt keine bearbeitbare Zeichnung.")
        encoded = base64.b64encode(data).decode("ascii")
        return JSONResponse(
            {
                "image": f"data:image/png;base64,{encoded}",
                "digest": digest_of(data),
                "title": target[-1][: -len(DRAWING_SUFFIX)],
            }
        )

    @router.post("/drawing/{path:path}")
    async def save(request: Request, session: SessionDep, path: str) -> Response:
        """Speichert eine neue Zeichnung (``name``) oder den neuen Stand einer vorhandenen
        (``src`` und ``digest``)."""
        require_write(request)
        async with request.form(max_files=1, max_fields=6) as form:
            token = form.get("csrf_token")
            if not tokens_equal(token if isinstance(token, str) else "", session.csrf_token):
                raise StarletteHTTPException(status_code=403)
            src, digest, wanted = (form_str(form.get(key)) for key in ("src", "digest", "name"))
            file = form.get("file")
            data = await file.read(MAX_IMAGE_BYTES + 1) if isinstance(file, UploadFile) else b""

        def handle() -> Response:
            parts = document(path)
            if len(data) > MAX_IMAGE_BYTES:
                return problem(413, "Die Zeichnung ist zu groß.")
            if not is_drawing(data):
                return problem(422, "Es kam keine Zeichnung an.")
            try:
                store.entry(parts)
                if src:
                    target = drawing(parts, src)
                    if not needs_approval(parts, session):
                        store.replace_image(target, data, session.user.username, expected=digest)
                        keep_text(target, data)
                        ctx.note(request, session, "Zeichnung ändern", "/".join(target))
                        return JSONResponse({"src": src, "path": "/".join(target), "new": False})
                    # Hier gibt die Leitung frei: Der Antrag bekommt eine eigene Datei, damit
                    # sich das Dokument nicht vor der Freigabe ändert.
                    folder, name = target[:-1], target[-1]
                else:
                    folder = (*parts[:-1], IMAGES_FOLDER)
                    stem = wanted.strip().removesuffix(DRAWING_SUFFIX) or "Zeichnung"
                    name = image_name(f"{stem}.png", data, "Zeichnung")
                    name = name.removesuffix(".png") + DRAWING_SUFFIX
                    with contextlib.suppress(StoreError):
                        store.make_folder(parts[:-1], IMAGES_FOLDER)
                stored = store.add_image(folder, name, data, suffix=DRAWING_SUFFIX)
                keep_text(stored, data)
            except ConflictError as exc:
                return problem(409, str(exc))
            except NotFoundError:
                return problem(404, "Den Ordner oder die Zeichnung gibt es nicht mehr.")
            except StoreError as exc:
                return problem(422, str(exc))
            ctx.note(request, session, "Zeichnung anlegen", "/".join(stored))
            markdown = snippet(parts[:-1], stored, DRAWING_SUFFIX)
            return JSONResponse(
                {
                    "markdown": markdown,
                    "src": markdown.partition("](")[2][:-1],
                    "alt": markdown.partition("](")[0][2:],
                    "path": relative((), stored),
                    "new": True,
                },
                status_code=201,
            )

        return await run_in_threadpool(handle)

    return router
