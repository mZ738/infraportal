"""Lizenzen und Zugänge: Sammelbearbeitung der Listen (seit 3.46.0).

Baustein und Ablauf: infraportal/bulkedit.py.
Hier steht nur, welche Felder je Liste gehen, was übersprungen wird und wie geschrieben wird.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import cast

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response
from starlette.concurrency import run_in_threadpool

from ... import bulkedit
from ...bulkedit import BulkField, BulkList, Change, Item, Row
from ...fielderrors import FormError
from ...repository import Session
from ...team_term import TERM
from ...ui.kit import SessionDep
from .. import lists
from ..models import Credential, License, Pool
from .common import PREFIX
from .context import WebContext

LICENSE_FILTERS = ("level", "q", "team")
CREDENTIAL_FILTERS = ("level", "q", "source", "hide", "locked", "team")


def _team(ctx: WebContext) -> BulkField:
    return BulkField("team", TERM.one, required=True, team=True, choices=ctx.team_choices)


def create_router(
    ctx: WebContext,
) -> tuple[APIRouter, Callable[[str], tuple[BulkField, ...]]]:
    """Seiten der Sammelbearbeitung und je Liste die Felder (für die Leiste über der Liste).

    Das Sachgebiet im Filter gilt nur, wenn es vorkommt (wie in der Liste)."""
    prefix, repository = PREFIX, ctx.repository
    router = APIRouter()

    def license_hits(f: dict[str, str]) -> list[tuple[int, object]]:
        team = ctx.team_filter(f.get("team", ""))
        rows = lists.license_rows(ctx.current().licenses, f.get("level", ""), f.get("q", ""), team)
        return [(view.item.id, view.item) for view in rows]

    def credential_hits(f: dict[str, str]) -> list[tuple[int, object]]:
        rows = lists.credential_rows(
            ctx.current().credentials,
            f.get("level", ""),
            f.get("q", ""),
            f.get("source", ""),
            f.get("hide", ""),
            f.get("locked", ""),
            ctx.team_filter(f.get("team", "")),
        )
        return [(view.item.id, view.item) for view in rows]

    def pool_by_name(known: Sequence[Pool], name: str) -> Pool | None:
        wanted = name.casefold()
        return next((pool for pool in known if pool.name.casefold() == wanted), None)

    def column(change: Change) -> str:
        return "pool_id" if change.field.key == "pool" else change.field.key

    def kinds() -> dict[str, BulkList]:
        """Je Liste Felder, Übersprungenes und Schreiben; Pools einmal je Anfrage geladen."""
        known = repository.pools()
        by_id = {pool.id: pool for pool in known}

        def license_item(change: Change, raw: object) -> Item:
            item = cast(License, raw)
            pool = by_id.get(item.pool_id or 0)
            key = change.field.key
            if key == "team":
                skip = ""
                if pool and pool.team and pool.team.casefold() != change.value.casefold():
                    skip = f"im Pool „{pool.name}“ mit {TERM.one} „{pool.team}“"
                return Item(item.id, item.label, item.team, skip)
            if key == "pool":
                target = pool_by_name(known, change.value) if change.value else None
                skip = ""
                if (
                    target
                    and target.team
                    and item.team
                    and target.team.casefold() != item.team.casefold()
                ):
                    skip = f"{TERM.one} „{item.team}“, der Pool hat „{target.team}“"
                return Item(item.id, item.label, pool.name if pool else "", skip)
            return Item(item.id, item.label, str(getattr(item, key)))

        def license_write(change: Change, rows: list[Row]) -> None:
            def value(row: Row) -> str | int | None:
                if change.field.key != "pool":
                    return row.new
                target = pool_by_name(known, row.new) if row.new else None
                return target.id if target else None

            repository.set_values("licenses", column(change), {r.id: value(r) for r in rows})

        def license_check(change: Change) -> None:
            if (
                change.field.key == "pool"
                and change.value
                and not pool_by_name(known, change.value)
            ):
                raise FormError.one("value", f"Pool „{change.value}“ gibt es nicht")

        members: dict[int, list[License]] = {}

        def pool_item(change: Change, raw: object) -> Item:
            item = cast(Pool, raw)
            if change.field.key != "team":
                return Item(item.id, item.name, item.responsible)
            if not members:
                for lic in repository.licenses():
                    if lic.pool_id is not None:
                        members.setdefault(lic.pool_id, []).append(lic)
            other = sorted(
                {
                    lic.label
                    for lic in members.get(item.id, ())
                    if lic.team and lic.team.casefold() != change.value.casefold()
                },
                key=str.casefold,
            )
            skip = f"Lizenzen mit anderem {TERM.one}: {', '.join(other)}" if other else ""
            return Item(item.id, item.name, item.team, skip)

        def credential_item(change: Change, raw: object) -> Item:
            item = cast(Credential, raw)
            return Item(item.id, item.name, str(getattr(item, change.field.key)))

        def plain(table: str) -> Callable[[Change, list[Row]], None]:
            def write(change: Change, rows: list[Row]) -> None:
                repository.set_values(table, column(change), {r.id: r.new for r in rows})

            return write

        def target(
            name: str,
            title: str,
            filters: tuple[str, ...],
            *,
            fields: tuple[BulkField, ...],
            hits: Callable[[dict[str, str]], list[tuple[int, object]]],
            item: Callable[[Change, object], Item],
            write: Callable[[Change, list[Row]], None],
            check: Callable[[Change], None] = lambda change: None,
        ) -> BulkList:
            return BulkList(
                title,
                f"{prefix}/{name}/bulk",
                f"{prefix}/{name}",
                filters,
                fields,
                hits,
                item,
                write,
                check,
            )

        return {
            "licenses": target(
                "licenses",
                "Lizenzen",
                LICENSE_FILTERS,
                fields=(
                    _team(ctx),
                    BulkField("tenants", "Mandant", multi=True, choices=ctx.tenant_choices),
                    BulkField("responsible", "Zuständig"),
                    BulkField(
                        "pool",
                        "Pool",
                        choices=lambda: [pool.name for pool in known],
                        hint="leer = aus dem Pool nehmen",
                    ),
                ),
                hits=license_hits,
                item=license_item,
                write=license_write,
                check=license_check,
            ),
            "pools": target(
                "pools",
                "Lizenzpools",
                (),
                fields=(_team(ctx), BulkField("responsible", "Zuständig")),
                hits=lambda f: [(pool.id, pool) for pool in known],
                item=pool_item,
                write=plain("license_pools"),
            ),
            "credentials": target(
                "credentials",
                "Zugänge",
                CREDENTIAL_FILTERS,
                fields=(_team(ctx), BulkField("owner", "Besitzer")),
                hits=credential_hits,
                item=credential_item,
                write=plain("credentials"),
            ),
        }

    def note(request: Request, session: Session, action: str, target: str = "") -> None:
        ctx.note(request, session, action, target, "ok")

    async def handle(request: Request, session: Session, name: str) -> Response:
        # kinds() lädt die Pools: wie alles nach dem Formular nicht in der Event-Loop.
        known = await run_in_threadpool(kinds)
        return await bulkedit.run(request, session, known[name], ctx.render, note)

    @router.post("/licenses/bulk", response_class=HTMLResponse)
    async def licenses_bulk(request: Request, session: SessionDep) -> Response:
        return await handle(request, session, "licenses")

    @router.post("/pools/bulk", response_class=HTMLResponse)
    async def pools_bulk(request: Request, session: SessionDep) -> Response:
        return await handle(request, session, "pools")

    @router.post("/credentials/bulk", response_class=HTMLResponse)
    async def credentials_bulk(request: Request, session: SessionDep) -> Response:
        return await handle(request, session, "credentials")

    def fields_of(name: str) -> tuple[BulkField, ...]:
        return kinds()[name].fields

    return router, fields_of
