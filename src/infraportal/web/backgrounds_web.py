"""Hintergrundbild (seit 3.53.0): Auslieferung und Festlegung der Verwaltung (backgrounds.py)."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException

from ..backgrounds import (
    BACKGROUND_THEMES,
    MAX_BACKGROUND_BYTES,
    SOURCE_BUNDLED,
    SOURCE_CUSTOM,
    SOURCE_NONE,
    SOURCES,
    image_kind,
)
from ..security import tokens_equal
from .common import _client_ip, logger
from .context import PortalContext

BACKGROUND_PATH = "/-/background"
SETTINGS_TARGET = "/admin/settings"
# Drei Bilder und die Felder; mehr nimmt das Formular nicht an.
_MAX_FORM_BYTES = len(BACKGROUND_THEMES) * MAX_BACKGROUND_BYTES + 64 * 1024


def create_router(ctx: PortalContext) -> APIRouter:
    router = APIRouter()
    store = ctx.backgrounds
    audit = ctx.audit
    current_session = ctx.current_session
    admin_session = ctx.admin_session
    redirect = ctx.redirect
    login_redirect = ctx.login_redirect

    @router.get(BACKGROUND_PATH + "/{theme}", include_in_schema=False)
    def background(request: Request, theme: str) -> Response:
        """Das Bild der Verwaltung für ein Design; nur angemeldet.

        ``no-cache`` mit ETag: Der Browser fragt bei jedem Seitenaufruf nach und bekommt 304,
        solange sich das Bild nicht geändert hat. Ein neues Bild gilt damit sofort.
        """
        # Ohne Anmeldung zur Anmeldung wie jede Seite (test_routen_matrix).
        if current_session(request) is None:
            return login_redirect("/")
        if theme not in BACKGROUND_THEMES:
            raise StarletteHTTPException(status_code=404)
        image = store.image(theme)
        if image is None:
            raise StarletteHTTPException(status_code=404)
        headers = {"Cache-Control": "private, no-cache", "ETag": image.etag}
        if request.headers.get("if-none-match") == image.etag:
            return Response(status_code=304, headers=headers)
        return Response(image.data, media_type=image.media_type, headers=headers)

    @router.post("/admin/settings/background")
    async def admin_background(request: Request) -> Response:
        """Je Design: kein Bild, mitgeliefert oder eigenes (hochgeladen oder das bisherige)."""
        session = await run_in_threadpool(admin_session, request)
        if session is None:
            return login_redirect(SETTINGS_TARGET)
        length = request.headers.get("content-length", "")
        if not length.isdigit() or int(length) > _MAX_FORM_BYTES:
            return redirect(f"{SETTINGS_TARGET}?msg=background_too_large#hintergrund")
        choices: dict[str, str] = {}
        uploads: dict[str, bytes] = {}
        async with request.form(
            max_files=len(BACKGROUND_THEMES), max_fields=8, max_part_size=4096
        ) as form:
            token = form.get("csrf_token")
            if not tokens_equal(token if isinstance(token, str) else "", session.csrf_token):
                raise StarletteHTTPException(status_code=403)
            for theme in BACKGROUND_THEMES:
                raw = form.get(f"source_{theme}")
                choice = raw if isinstance(raw, str) and raw in SOURCES else ""
                if not choice:
                    raise StarletteHTTPException(status_code=400)
                choices[theme] = choice
                upload = form.get(f"file_{theme}")
                if isinstance(upload, UploadFile) and upload.filename:
                    data = await upload.read(MAX_BACKGROUND_BYTES + 1)
                    if data:
                        uploads[theme] = data
        # Erst alles prüfen, dann speichern: Ein Fehler lässt alle drei Designs unverändert.
        overview = await run_in_threadpool(store.overview)
        for theme, choice in choices.items():
            if theme in uploads:
                data = uploads[theme]
                if len(data) > MAX_BACKGROUND_BYTES:
                    return redirect(f"{SETTINGS_TARGET}?msg=background_too_large#hintergrund")
                if image_kind(data) is None:
                    return redirect(f"{SETTINGS_TARGET}?msg=background_invalid#hintergrund")
                if choice != SOURCE_CUSTOM:
                    # Eine gewählte Datei heißt „dieses Bild“, auch wenn der Knopf daneben steht.
                    choices[theme] = SOURCE_CUSTOM
            elif choice == SOURCE_CUSTOM and overview[theme].source != SOURCE_CUSTOM:
                return redirect(f"{SETTINGS_TARGET}?msg=background_missing#hintergrund")
        actor, ip = session.user.username, _client_ip(request)

        def apply() -> list[str]:
            changed: list[str] = []
            for theme, choice in choices.items():
                before = overview[theme].source
                if choice == SOURCE_NONE:
                    if before != SOURCE_NONE:
                        store.set_none(theme)
                        changed.append(f"{theme}=keins")
                elif choice == SOURCE_BUNDLED:
                    if before != SOURCE_BUNDLED:
                        store.set_bundled(theme, actor)
                        changed.append(f"{theme}=mitgeliefert")
                elif theme in uploads:
                    store.set_custom(theme, uploads[theme], actor)
                    changed.append(f"{theme}=eigenes")
            if changed:
                audit.record(actor, ip, "Hintergrundbild ändern", target=", ".join(changed))
            return changed

        changed = await run_in_threadpool(apply)
        if changed:
            logger.info("Hintergrundbild durch %s: %s", actor, ", ".join(changed))
        message = "background_saved" if changed else "settings_unchanged"
        return redirect(f"{SETTINGS_TARGET}?msg={message}#hintergrund")

    return router
