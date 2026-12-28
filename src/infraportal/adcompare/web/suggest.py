"""AD-Vergleich: Vorschläge beim Tippen, Konten und Gruppen."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from ...integrations.ldap.directory import DirectoryError
from ...ui.kit import SessionDep
from .common import AD_UNAVAILABLE, MAX_SUGGEST, MIN_SUGGEST, _clean, logger
from .context import AdcompareContext


def create_router(ctx: AdcompareContext) -> APIRouter:
    lookup, configured = ctx.lookup, ctx.configured
    router = APIRouter()

    def suggestion(request: Request) -> tuple[str, str] | None:
        """Begriff und Domäne, wenn beides für eine Abfrage ans AD reicht."""
        term, domain = _clean(
            request.query_params.get("q", ""), request.query_params.get("domain", "")
        )
        if not configured or len(term) < MIN_SUGGEST or not ctx.domain_known(domain):
            return None
        return term, domain

    @router.get("/suggest")
    def suggest(request: Request, session: SessionDep) -> Response:
        """Vorschläge beim Tippen: Konten der gewählten Domäne, ohne ihre Gruppen."""
        asked = suggestion(request)
        if asked is None:
            return JSONResponse({"users": []})
        try:
            found = lookup.search_users(*asked, MAX_SUGGEST)
        except DirectoryError as exc:
            logger.warning("Vorschläge (Konten) gescheitert: %s", type(exc).__name__)
            return JSONResponse({"users": [], "error": AD_UNAVAILABLE})
        return JSONResponse(
            {"users": [{"sam": user.sam, "name": user.display_name} for user in found]}
        )

    @router.get("/suggest-groups")
    def suggest_groups(request: Request, session: SessionDep) -> Response:
        """Vorschläge beim Tippen: Namen von Gruppen der gewählten Domäne, ohne Mitglieder."""
        asked = suggestion(request)
        if asked is None:
            return JSONResponse({"groups": []})
        try:
            found = lookup.search_groups(*asked, MAX_SUGGEST)
        except DirectoryError as exc:
            logger.warning("Vorschläge (Gruppen) gescheitert: %s", type(exc).__name__)
            return JSONResponse({"groups": [], "error": AD_UNAVAILABLE})
        return JSONResponse({"groups": [{"name": group.name} for group in found]})

    return router
