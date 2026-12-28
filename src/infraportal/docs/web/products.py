"""Dokumentation: eine Seite je Produkt (seit 3.70.0).

Die Namen kommen nur aus den Produkten der Server; die Seite ist
ein Markdown-Dokument im Ordnerbaum, im Ordner ``Produkte`` des Sachgebiets, dem die Server mit
dem Produkt angehören; gefunden wird sie über die Suche der Dokumentation und des Portals;
anlegen darf, wer in der Dokumentation schreiben darf.
"""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from ...db import utc_now
from ...lists import split_list
from ...tasklinks import RefNames
from ...ui.kit import SessionDep, posted, require_write
from ..markdown import Rendered, references, render
from ..repository import STATUS_DRAFT
from ..store import NotFoundError, StoreError, check_name
from .common import href, resolver
from .context import DocsContext

FOLDER = "Produkte"

TEMPLATE = """# {name}

Seite zum Produkt {name}: bekannte Fehler, ihre Behebung und Hinweise für den Betrieb.

## Fehler

-

## Behebung

-

## Hinweise

-
"""


@dataclass(frozen=True, slots=True)
class Place:
    """Die Seite eines Produkts in einem Sachgebiet."""

    team: str
    servers: int
    parts: tuple[str, ...] | None  # None: Der Name taugt nicht als Dateiname.
    exists: bool
    body: Rendered | None


def create_router(ctx: DocsContext) -> APIRouter:
    router = APIRouter()
    store = ctx.store

    def known(teams: list[str]) -> dict[str, dict[str, int]]:
        """Produkt (wie zuerst geschrieben) → Sachgebiet der Dokumentation → Zahl der Server.

        Server zählen für das Sachgebiet, dessen Ordner so heißt wie ihr Sachgebiet (ohne
        Beachtung der Groß-/Kleinschreibung); andere Sachgebiete sieht dieser Benutzer nicht."""
        folders = {team.casefold(): team for team in teams}
        found: dict[str, dict[str, int]] = {}
        spelled: dict[str, str] = {}
        for server_team, products in ctx.server_products():
            team = folders.get(server_team.casefold())
            if team is None:
                continue
            for product in split_list(products):
                name = spelled.setdefault(product.casefold(), product)
                per_team = found.setdefault(name, {})
                per_team[team] = per_team.get(team, 0) + 1
        return dict(sorted(found.items(), key=lambda item: item[0].casefold()))

    def place(team: str, product: str, servers: int, session: SessionDep) -> Place:
        try:
            parts = (team, FOLDER, check_name(product))
        except StoreError:
            return Place(team, servers, None, False, None)
        try:
            document = store.read(parts)
        except (NotFoundError, StoreError):
            return Place(team, servers, parts, False, None)
        names = RefNames(ctx.database, ctx.allowed(session))
        body = render(
            document.text,
            names.lookup(references(document.text)),
            link=resolver(store, parts[:-1], "view"),
            image=resolver(store, parts[:-1], "raw"),
        )
        return Place(team, servers, parts, True, body)

    @router.get("/produkte")
    def products(request: Request, session: SessionDep, name: str = "") -> Response:
        products = known(ctx.teams())
        wanted = " ".join(name.split())
        chosen = next((p for p in products if p.casefold() == wanted.casefold()), "")
        places = (
            [place(team, chosen, count, session) for team, count in products[chosen].items()]
            if chosen
            else []
        )
        return ctx.render(
            request,
            "products.html",
            session,
            products=products,
            wanted=wanted,
            chosen=chosen,
            places=places,
        )

    @router.post("/produkte")
    async def create(request: Request, session: SessionDep) -> Response:
        require_write(request)
        fields = await posted(request, session, "team", "name", max_fields=4)

        def handle() -> Response:
            products = known(ctx.teams())
            chosen = next((p for p in products if p.casefold() == fields["name"].casefold()), "")
            team = fields["team"]
            if not chosen or team not in products[chosen]:
                raise StarletteHTTPException(status_code=404)
            try:
                name = check_name(chosen)
            except StoreError:
                raise StarletteHTTPException(status_code=404) from None
            folder = (team, FOLDER)
            try:
                if not any(e.is_dir and e.name == FOLDER for e in store.children((team,))):
                    store.make_folder((team,), FOLDER)
                parts = store.create(
                    folder, name, session.user.username, TEMPLATE.format(name=chosen)
                )
            except NotFoundError:
                raise StarletteHTTPException(status_code=404) from None
            except StoreError:
                # Inzwischen von jemand anderem angelegt: dann eben diese Seite.
                return RedirectResponse(href((*folder, name)), status_code=303)
            doc = ctx.record(session.user.username, parts, "angelegt")
            if doc is not None:
                today = ctx.today()
                ctx.review.assign(
                    [doc.id],
                    session.user.id,
                    ctx.review.proposal(folder, today),
                    by=session.user.username,
                    today=today,
                    now=utc_now(),
                )
                ctx.docs.set_status(doc.id, STATUS_DRAFT, utc_now())
            ctx.note(request, session, "Produktseite anlegen", "/".join(parts))
            return RedirectResponse(href(parts, "edit") + "?msg=added", status_code=303)

        return await run_in_threadpool(handle)

    return router
