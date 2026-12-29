"""AD-Vergleich: die Gruppen eines oder zweier Benutzer, auch als CSV."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from ... import csvexport
from ...ui.kit import SessionDep
from ..compare import STATUS_TITLES
from .context import AdcompareContext


def create_router(ctx: AdcompareContext) -> APIRouter:
    users, log, page, target_view = ctx.users, ctx.note, ctx.page, ctx.target_view
    router = APIRouter()

    @router.get("/", response_class=HTMLResponse)
    def index(request: Request, session: SessionDep) -> Response:
        """Ein Benutzer: seine Gruppen. Zwei Benutzer: beide Listen Zeile für Zeile."""
        result = users(request.query_params)
        log(request, session, "AD-Gruppen ansehen", [side.label for side in result.answered])
        # Sollvorlagen (seit 3.69.0): nur für einen einzelnen Benutzer.
        target = (
            target_view(
                request.query_params.getlist("vorlage"), None if result.both else result.left
            )
            if target_view is not None
            else None
        )
        return page(request, session, "index.html", result, target)

    @router.get("/export.csv")
    def export(request: Request, session: SessionDep) -> Response:
        """Was die Seite zeigt, als CSV: mit denselben Schaltern, also auch „nur Unterschiede“."""
        result = users(request.query_params)
        if not result.answered:
            raise StarletteHTTPException(status_code=404)
        labels = [side.label for side in result.answered]
        log(request, session, "AD-Gruppen exportieren", labels)
        name = "ad-vergleich-" + "-".join(label.split("@")[0] for label in labels)
        if result.both:
            return csvexport.response(
                f"{name}.csv",
                [*labels, "Ergebnis"],
                [
                    (
                        row.left.name if row.left else "",
                        row.right.name if row.right else "",
                        STATUS_TITLES[row.status],
                    )
                    for row in result.rows
                ],
            )
        return csvexport.response(
            f"{name}.csv",
            ["Gruppe", "Domäne", "Geerbt über"],
            [(group.name, group.domain, group.via) for group in result.single],
        )

    return router
