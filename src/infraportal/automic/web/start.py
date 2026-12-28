"""Automic: freigegebene Objekte starten und beschreiben."""

from __future__ import annotations

from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from ...ui.kit import SessionDep, posted, require_write
from ..client import AutomicError
from .common import PREFIX, startable_for_request
from .context import AutomicContext


def create_router(ctx: AutomicContext) -> APIRouter:
    repository, config, sync, render = ctx.repository, ctx.config, ctx.sync, ctx.render
    note, labelled = ctx.note, ctx.labelled
    router = APIRouter()

    @router.get("/start", response_class=HTMLResponse)
    def start_page(request: Request, session: SessionDep, name: str = "") -> Response:
        wanted = name.strip().upper()
        if wanted:
            # Seit 4.7.0: ein Objekt eines fremden Sachgebiets wie ein nicht freigegebenes.
            if wanted not in startable_for_request(config):
                raise StarletteHTTPException(status_code=404)
            require_write(request)
            return render(
                request,
                "start_confirm.html",
                session,
                object_name=wanted,
                description=repository.start_descriptions().get(wanted, ""),
            )
        return render(request, "start.html", session, descriptions=repository.start_descriptions())

    @router.post("/start")
    async def start(request: Request, session: SessionDep) -> Response:
        require_write(request)
        form = await posted(request, session, "name", "confirm")
        name = form["name"].strip().upper()
        # Hier und nicht in handle(): Die Einschränkung gehört zur Anfrage.
        allowed = startable_for_request(config)

        def handle() -> Response:
            if not config.enabled:
                return RedirectResponse(f"{PREFIX}/start?msg=off", status_code=303)
            if name not in allowed:
                note(request, session, "Automic-Objekt starten", name[:200], "nicht freigegeben")
                return RedirectResponse(f"{PREFIX}/start?msg=not_startable", status_code=303)
            if form["confirm"] != "1":
                target = urlencode({"name": name, "msg": "confirm"})
                return RedirectResponse(f"{PREFIX}/start?{target}", status_code=303)
            try:
                run_id = sync.client.execute(name)
            except AutomicError as exc:
                note(request, session, "Automic-Objekt starten", name, "fehlgeschlagen")
                return render(
                    request,
                    "start.html",
                    session,
                    result=(False, f"{labelled(name)} wurde nicht gestartet: {exc}"),
                    descriptions=repository.start_descriptions(),
                )
            note(request, session, "Automic-Objekt starten", f"{name} (Lauf {run_id})", "gestartet")
            return render(
                request,
                "start.html",
                session,
                result=(
                    True,
                    f"{labelled(name)} gestartet, Lauf {run_id}. Er erscheint nach dem nächsten"
                    " Abruf in der Liste.",
                ),
                descriptions=repository.start_descriptions(),
            )

        return await run_in_threadpool(handle)

    @router.post("/start/description")
    async def start_description(request: Request, session: SessionDep) -> Response:
        """Seit 3.58.0: Beschreibung eines Objekts der Freigabeliste; nur Admins."""
        if not session.user.is_admin:
            raise StarletteHTTPException(status_code=403)
        form = await posted(request, session, "name", "description")
        name = form["name"].strip().upper()
        if name not in config.startable:
            raise StarletteHTTPException(status_code=404)

        def handle() -> Response:
            try:
                repository.set_start_description(name, form["description"], session.user.username)
            except ValueError as exc:
                return render(
                    request,
                    "start.html",
                    session,
                    status_code=400,
                    result=(False, f"{name}: {exc}"),
                    descriptions=repository.start_descriptions(),
                )
            note(request, session, "Beschreibung eines Automic-Objekts setzen", name, "gespeichert")
            return RedirectResponse(f"{PREFIX}/start?msg=description_saved", status_code=303)

        return await run_in_threadpool(handle)

    return router
