"""Vorschläge für ``#``-Verweise beim Tippen, für alle Anwendungen: ``/refs`` (seit 3.57.0).

``/-/static/refs.js`` fragt hier, sobald hinter ``#`` eine Art von Eintrag steht (``#systems/…``).
Gesucht wird mit der Portal-Suche (``portalsearch.py``), nur in der Anwendung dieser Art und nur,
wenn der Benutzer sie öffnen darf; die Einschränkung nach Sachgebiet bringt die Verbindung mit.
Bis 3.56.0 hatten Aufgaben und Dokumentation je eine eigene Kopie von Route und Skript.
"""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from ..tasklinks import TASKS_PREFIX, RefNames, suggest, targets_for
from .context import PortalContext


def create_router(ctx: PortalContext) -> APIRouter:
    router = APIRouter()
    settings = ctx.settings

    @router.get("/refs")
    def refs(request: Request, target: str = "", q: str = "") -> Response:
        session = ctx.current_session(request)
        if session is None:
            return ctx.login_redirect("/")
        user = session.user

        def allowed(app: str) -> bool:
            return settings.is_enabled(app) and user.can_use(app)

        found = next((t for t in targets_for(allowed) if t.prefix == target), None)
        if found is None:
            # Unbekannte Art oder eine Anwendung, die der Benutzer nicht öffnen darf: Beides
            # sieht gleich aus.
            return JSONResponse({"items": [], "more": False}, status_code=404)
        hits, more = suggest(ctx.database, found, q)
        # Titel einer Aufgabe: Verweise darin als Namen, nach den Rechten dieses Benutzers.
        names = RefNames(ctx.database, allowed)
        plain = names.plain if found.prefix == TASKS_PREFIX else str
        return JSONResponse(
            {
                "items": [
                    {"token": f"#{hit.ref}", "title": plain(hit.title), "detail": hit.detail}
                    for hit in hits
                ],
                "more": more,
            }
        )

    return router
