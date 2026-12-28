"""Software: Sammelbearbeitung der Produktliste (seit 3.46.0, Stufe 4).

Ablauf und Baustein: infraportal/bulkedit.py. Ein
Produkt hat als einziges pflegbares Feld neben Name und Ordner das Sachgebiet; die Liste hat
keine Filter, „alle Treffer“ sind also alle Produkte. Leer = Standard-Software (seit 3.46.0): Die
sehen alle, ändern aber nur Benutzer ohne Einschränkung; Eingeschränkte setzen ein eigenes.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import cast

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from ... import bulkedit, teams
from ...bulkedit import BulkField, BulkList, Change, Item, Row
from ...fielderrors import FormError
from ...repository import Session
from ...team_term import TERM
from ...ui.kit import SessionDep
from ..repository import Product
from .common import PREFIX, standard_locked, team_required
from .context import SoftwareContext

STANDARD = "Standard-Software, ändern nur Benutzer ohne Einschränkung"


def fields(team_choices: Callable[[], Sequence[str]]) -> tuple[BulkField, ...]:
    return (
        BulkField(
            "team",
            TERM.one,
            team=True,
            choices=team_choices,
            hint="leer = Standard-Software, die alle sehen",
        ),
    )


def create_router(ctx: SoftwareContext, team_choices: Callable[[], Sequence[str]]) -> APIRouter:
    router = APIRouter()
    repository = ctx.repository

    def item(change: Change, raw: object) -> Item:
        product = cast(Product, raw)
        skip = STANDARD if standard_locked(product) else ""
        return Item(product.id, product.name, product.team, skip)

    def check(change: Change) -> None:
        if not change.value and team_required():
            raise FormError.one("value", teams.team_required())

    def write(change: Change, rows: list[Row]) -> None:
        repository.set_teams({row.id: row.new for row in rows})

    def target() -> BulkList:
        return BulkList(
            "Software",
            f"{PREFIX}/bulk",
            f"{PREFIX}/",
            (),
            fields(team_choices),
            lambda f: [(product.id, product) for product in repository.list_products()],
            item,
            write,
            check,
        )

    def note(request: Request, session: Session, action: str, target: str = "") -> None:
        ctx.note(request, session, action, target)

    @router.post("/bulk", response_class=HTMLResponse)
    async def products_bulk(request: Request, session: SessionDep) -> Response:
        return await bulkedit.run(request, session, target(), ctx.render, note)

    return router
