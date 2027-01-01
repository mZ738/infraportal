"""Software: Soll/Ist je Server und das Soll eines Produkts (seit 3.69.0, ``required.py``)."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from ... import edits
from ...lists import normalize_list
from ...team_term import TERM
from ...ui.kit import SessionDep, posted, require_write
from .. import required
from .common import PREFIX, required_values, standard_locked
from .context import SoftwareContext
from .install import MAX_SERVERS

FORM_FIELDS = ("every", "teams", "products")


def create_router(ctx: SoftwareContext) -> APIRouter:
    router = APIRouter()
    repository = ctx.repository

    @router.get("/soll", response_class=HTMLResponse)
    def required_page(request: Request, session: SessionDep) -> Response:
        products = repository.list_products()
        found = required.states(
            products, ctx.install_targets(), ctx.server_facts(), repository.installed()
        )
        return ctx.render(
            request,
            "required.html",
            session,
            states=found,
            gaps=required.gaps(found),
            max_servers=MAX_SERVERS,
        )

    @router.post("/products/{product_id}/required")
    async def product_required(request: Request, product_id: int, session: SessionDep) -> Response:
        require_write(request)
        fields = await posted(request, session, *FORM_FIELDS, edits.SEEN)

        def handle() -> Response:
            product = ctx.load(product_id)
            if standard_locked(product):
                raise StarletteHTTPException(status_code=403)

            def back(message: str) -> Response:
                return RedirectResponse(
                    f"{PREFIX}/products/{product.id}?msg={message}#soll", status_code=303
                )

            try:
                teams = normalize_list(fields["teams"], TERM.many)
                products = normalize_list(fields["products"], "Produkte")
            except ValueError:
                return back("required_invalid")
            every = fields["every"] == "1"
            try:
                with edits.guard(
                    repository.database,
                    f"software/required/{product.id}",
                    lambda: required_values(ctx.load(product_id)),
                    {**fields, "teams": teams, "products": products},
                    {"every": "Alle Windows-Server", "teams": TERM.many, "products": "Produkte"},
                    session,
                ):
                    repository.set_requirement(
                        product.id, every=every, teams=teams, products=products
                    )
            except edits.EditConflictError:
                return back("edit_conflict")
            parts = [required.REASON_ALL] if every else []
            parts += [f"{TERM.many} {teams}"] if teams else []
            parts += [f"Produkte {products}"] if products else []
            ctx.note(
                request,
                session,
                "Software-Soll ändern",
                f"{product.name}: {'; '.join(parts) or 'kein Soll'}",
            )
            return back("required")

        return await run_in_threadpool(handle)

    return router
