"""AD-Vergleich: die Mitglieder einer oder zweier Gruppen, auch als CSV (seit 3.22.0)."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from ... import csvexport
from ...ui.kit import SessionDep
from ..members import MEMBER_TITLES
from .context import AdcompareContext


def create_router(ctx: AdcompareContext) -> APIRouter:
    groups, log, page = ctx.groups, ctx.note, ctx.page
    router = APIRouter()

    @router.get("/gruppen", response_class=HTMLResponse)
    def group_page(request: Request, session: SessionDep) -> Response:
        """Eine Gruppe: ihre Mitglieder. Zwei Gruppen: wer in beiden ist und wer nur in einer."""
        result = groups(request.query_params)
        log(
            request,
            session,
            "AD-Gruppenmitglieder ansehen",
            [side.label for side in result.answered],
        )
        return page(request, session, "groups.html", result)

    @router.get("/gruppen/export.csv")
    def group_export(request: Request, session: SessionDep) -> Response:
        result = groups(request.query_params)
        if not result.answered:
            raise StarletteHTTPException(status_code=404)
        labels = [side.label for side in result.answered]
        log(request, session, "AD-Gruppenmitglieder exportieren", labels)
        name = "ad-gruppen-" + "-".join(label.split("@")[0] for label in labels)
        if result.both:
            return csvexport.response(
                f"{name}.csv",
                ["Konto", "Name", *labels, "Ergebnis"],
                [
                    (
                        row.user.sam,
                        row.user.display_name,
                        "ja" if row.left else "",
                        "ja" if row.right else "",
                        MEMBER_TITLES[row.status],
                    )
                    for row in result.rows
                ],
            )
        return csvexport.response(
            f"{name}.csv",
            ["Konto", "Name", "Geerbt über"],
            [(user.sam, user.display_name, user.via) for user in result.single],
        )

    return router
