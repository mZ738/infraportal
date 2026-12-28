"""Git: persönliche Zugriffstoken anlegen und widerrufen."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from ...db import utc_now
from ...repository import Session
from ...ui.kit import SessionDep, can_write, posted
from ..repository import MAX_TOKEN_NAME, NO_EXPIRY, TOKEN_DAYS
from .common import PREFIX
from .context import GitContext


def create_router(ctx: GitContext) -> APIRouter:
    router = APIRouter()
    repos = ctx.repos

    def tokens_page(request: Request, session: Session, *, new_token: str = "") -> Response:
        return ctx.render(
            request,
            "tokens.html",
            session,
            tokens=repos.tokens(session.user.id),
            now=utc_now(),
            new_token=new_token,
            username=session.user.username,
            example=f"{ctx.base_url(request)}{PREFIX}/<name>.git",
        )

    @router.get("/tokens", response_class=HTMLResponse)
    def tokens(request: Request, session: SessionDep) -> Response:
        return tokens_page(request, session)

    @router.post("/tokens/new", response_class=HTMLResponse)
    async def token_new(request: Request, session: SessionDep) -> Response:
        values = await posted(request, session, "name", "days", "write")

        def handle() -> Response:
            name = " ".join(values["name"].split())[:MAX_TOKEN_NAME]
            days = int(values["days"]) if values["days"].isdigit() else -1
            if not name or days not in (*TOKEN_DAYS, NO_EXPIRY):
                return RedirectResponse(f"{PREFIX}/tokens?msg=token-bad", status_code=303)
            # Wer in der Anwendung nur liest, bekommt nie ein Token, das schreibt.
            write = values["write"] == "1" and can_write(request)
            try:
                _, plain = repos.create_token(session.user.id, name, write, days, utc_now())
            except ValueError:
                return RedirectResponse(f"{PREFIX}/tokens?msg=token-many", status_code=303)
            # Der Name des Tokens, nie das Token selbst.
            ctx.note(
                request,
                session,
                "Git: Token anlegen",
                f"{name} ({'schreiben' if write else 'lesen'},"
                f" {f'{days} Tage' if days else 'ohne Ablauf'})",
            )
            return tokens_page(request, session, new_token=plain)

        return await run_in_threadpool(handle)

    @router.post("/tokens/{token_id:int}/revoke")
    async def token_revoke(request: Request, session: SessionDep, token_id: int) -> Response:
        await posted(request, session)

        def handle() -> Response:
            if not repos.revoke_token(session.user.id, token_id, utc_now()):
                raise StarletteHTTPException(status_code=404)
            ctx.note(request, session, "Git: Token widerrufen", f"Nr. {token_id}")
            return RedirectResponse(f"{PREFIX}/tokens?msg=revoked", status_code=303)

        return await run_in_threadpool(handle)

    return router
