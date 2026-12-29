"""Lizenzen und Zugänge: Konten in Diensten und Aufgaben, die in keinem Zugang stehen."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from ... import csvexport, teamscope
from ...config import SYSTEMS_APP
from ...ui.kit import SessionDep, sees
from ..accounts import Inventory, Unassigned, unassigned
from .context import WebContext


def create_router(ctx: WebContext) -> APIRouter:
    router = APIRouter()

    def found(request: Request, query: str) -> tuple[Inventory, list[Unassigned]]:
        """Nur, wer auch „Server / Systeme“ sieht: Die Angaben stammen von dort."""
        if ctx.inventory is None or not sees(request, SYSTEMS_APP):
            raise StarletteHTTPException(status_code=404)
        inventory = ctx.inventory()
        with teamscope.unrestricted():
            everyone = ctx.repository.credentials()
        rows = unassigned(inventory, everyone, ctx.repository.credentials())
        wanted = query.casefold()
        return inventory, [
            row
            for row in rows
            if wanted in row.account.casefold()
            or any(wanted in f"{use.server} {use.title}".casefold() for use in row.uses)
        ]

    @router.get("/konten", response_class=HTMLResponse)
    def accounts(request: Request, session: SessionDep, q: str = "") -> Response:
        query = q.strip()[:200]
        inventory, rows = found(request, query)
        return ctx.render(
            request,
            "accounts.html",
            session,
            inventory=inventory,
            rows=rows,
            query=query,
            restricted=teamscope.current() is not None,
        )

    @router.get("/konten.csv")
    def accounts_csv(request: Request, session: SessionDep, q: str = "") -> Response:
        _, rows = found(request, q.strip()[:200])
        ctx.note(request, session, "Konten ohne Zugang exportieren", f"{len(rows)} Konten", "ok")
        return csvexport.response(
            "konten-ohne-zugang.csv",
            ["Konto", "Lokal auf", "Server", "Art", "Name", "Stand", "Gemeldet", "Vielleicht"],
            [
                (
                    row.account,
                    row.local_on,
                    use.server,
                    use.kind,
                    use.title,
                    use.state,
                    use.reported_at.astimezone(ctx.zone).strftime("%d.%m.%Y %H:%M"),
                    ", ".join(item.name for item in row.maybe),
                )
                for row in rows
                for use in row.uses
            ],
        )

    return router
