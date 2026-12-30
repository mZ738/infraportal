"""Dokumentation: Bilder in ein Dokument einfügen: hochladen (Knopf „Bild“, Strg+V, Ziehen)
und aus der Ablage wählen (``#Bilder/`` im Textfeld). Eingefügt wird normales Markdown mit
einem Pfad relativ zum Dokument; die Anzeige löst ihn wie jeden Bildverweis auf."""

from __future__ import annotations

import contextlib

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException

from ...security import tokens_equal
from ...team_term import TERM
from ...ui.kit import SessionDep, form_str, require_write
from ..store import (
    IMAGE_SUFFIXES,
    MARKDOWN_SUFFIX,
    MAX_IMAGE_BYTES,
    Node,
    NotFoundError,
    StoreError,
    clean,
    image_name,
)
from .context import DocsContext

IMAGES_FOLDER = "Bilder"
"""Vorgabe für neue Bilder: dieser Unterordner neben dem Dokument; er wird bei Bedarf angelegt."""
MAX_IMAGE_HITS = 30


def relative(base: tuple[str, ...], target: tuple[str, ...]) -> str:
    """Pfad von Ordner ``base`` zur Datei ``target`` (beide im selben Sachgebiet)."""
    common = 0
    while common < min(len(base), len(target) - 1) and base[common] == target[common]:
        common += 1
    return "/".join([".."] * (len(base) - common) + list(target[common:]))


def snippet(base: tuple[str, ...], target: tuple[str, ...], suffix: str = "") -> str:
    """Markdown für das Bild ``target`` in einem Dokument im Ordner ``base``.

    Leerzeichen, Klammern und ``%`` im Pfad werden kodiert, damit Markdown das Ziel als
    Ganzes liest; Umlaute bleiben lesbar. Der Name ohne Endung ist der Alternativtext."""
    path = relative(base, target)
    for plain, coded in (
        ("%", "%25"),
        (" ", "%20"),
        ("(", "%28"),
        (")", "%29"),
        ("<", "%3C"),
        (">", "%3E"),
    ):
        path = path.replace(plain, coded)
    alt = target[-1].removesuffix(suffix) if suffix else target[-1].rpartition(".")[0]
    alt = alt or target[-1]
    alt = alt.replace("[", "(").replace("]", ")")
    return f"![{alt}]({path})"


def problem(status: int, message: str) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status)


def create_router(ctx: DocsContext) -> APIRouter:
    router = APIRouter()
    store = ctx.store

    def document(path: str) -> tuple[str, ...]:
        parts = ctx.locate(path)
        if len(parts) < 2 or not parts[-1].lower().endswith(MARKDOWN_SUFFIX):
            raise StarletteHTTPException(status_code=404)
        try:
            store.entry(parts)
        except NotFoundError:
            raise StarletteHTTPException(status_code=404) from None
        return parts

    @router.get("/image-folders/{path:path}")
    def image_folders(request: Request, session: SessionDep, path: str) -> JSONResponse:
        """Die Ordner des Sachgebiets, in die ein neues Bild für dieses Dokument kann."""
        require_write(request)
        parts = document(path)
        default = (*parts[:-1], IMAGES_FOLDER)
        found: list[tuple[str, ...]] = [(parts[0],)]

        def walk(nodes: tuple[Node, ...]) -> None:
            for node in nodes:
                if node.entry.is_dir:
                    found.append(tuple(node.entry.rel.split("/")))
                    walk(node.children)

        walk(store.tree(parts[0])[0])
        folders = [{"path": "/".join(f), "label": "/".join(f), "new": False} for f in found]
        if default not in found:
            folders.append({"path": "/".join(default), "label": "/".join(default), "new": True})
        folders.sort(key=lambda item: str(item["path"]).casefold())
        return JSONResponse({"folders": folders, "default": "/".join(default)})

    @router.get("/images/{path:path}")
    def images(request: Request, session: SessionDep, path: str, q: str = "") -> JSONResponse:
        """Bilder des Sachgebiets für ``#Bilder/``: Suche im Pfad, die nahen zuerst."""
        require_write(request)
        parts = document(path)
        words = q.casefold().split()
        here = "/".join(parts[:-1]).casefold() + "/"
        hits = [
            entry
            for entry in store.files(parts[0], lambda name: name.lower().endswith(IMAGE_SUFFIXES))
            if all(word in entry.rel.casefold() for word in words)
        ]
        hits.sort(key=lambda e: (not e.rel.casefold().startswith(here), e.rel.casefold()))
        return JSONResponse(
            {
                "items": [
                    {
                        "token": snippet(parts[:-1], tuple(entry.rel.split("/"))),
                        "title": entry.name,
                        "detail": entry.rel.rpartition("/")[0],
                    }
                    for entry in hits[:MAX_IMAGE_HITS]
                ],
                "more": len(hits) > MAX_IMAGE_HITS,
            }
        )

    @router.post("/upload/{path:path}")
    async def upload(request: Request, session: SessionDep, path: str) -> Response:
        """Legt ein Bild ab und liefert das Markdown für die Schreibmarke (JSON)."""
        require_write(request)
        async with request.form(max_files=1, max_fields=4) as form:
            token = form.get("csrf_token")
            if not tokens_equal(token if isinstance(token, str) else "", session.csrf_token):
                raise StarletteHTTPException(status_code=403)
            chosen = form_str(form.get("folder"))
            file = form.get("file")
            filename = (file.filename or "") if isinstance(file, UploadFile) else ""
            data = await file.read(MAX_IMAGE_BYTES + 1) if isinstance(file, UploadFile) else b""

        def handle() -> Response:
            parts = document(path)
            if not data:
                return problem(422, "Es kam keine Datei an.")
            if len(data) > MAX_IMAGE_BYTES:
                return problem(
                    413, f"Das Bild ist größer als {MAX_IMAGE_BYTES // (1024 * 1024)} MiB."
                )
            default = (*parts[:-1], IMAGES_FOLDER)
            try:
                folder = clean(chosen) if chosen else default
            except NotFoundError:
                return problem(422, "Den Ordner gibt es nicht.")
            if not folder or folder[0] != parts[0]:
                return problem(422, f"Ein Bild liegt im {TERM.one} des Dokuments.")
            # Aus der Zwischenablage kommt ein Bild ohne Namen: Datum und Uhrzeit, z. B.
            # „Bild 2026-12-10 0715“; ein zweites in derselben Minute bekommt eine Nummer.
            day, _, clock = ctx.stamp().partition(" ")
            fallback = f"Bild {'-'.join(reversed(day.split('.')))} {clock.replace(':', '')}"
            try:
                name = image_name(filename, data, fallback)
                if folder == default:
                    # Gibt es den Ordner schon, bleibt es dabei; fehlt er dann noch immer,
                    # scheitert add_image mit NotFoundError.
                    with contextlib.suppress(StoreError):
                        store.make_folder(parts[:-1], IMAGES_FOLDER)
                stored = store.add_image(folder, name, data)
            except NotFoundError:
                return problem(422, "Den Ordner gibt es nicht.")
            except StoreError as exc:
                return problem(422, str(exc))
            ctx.note(request, session, "Bild hochladen", "/".join(stored))
            return JSONResponse(
                {"markdown": snippet(parts[:-1], stored), "path": "/".join(stored)},
                status_code=201,
            )

        return await run_in_threadpool(handle)

    return router
