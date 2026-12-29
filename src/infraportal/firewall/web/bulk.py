"""Firewall-Management: Sammelbearbeitung der Übersicht (seit 3.46.0, Stufe 3).

Zwei Listen auf einer Seite: die Client-Netze und bei einer Netzsuche die Regeln, die das Netz
betreffen. Die Stammdaten der Server bearbeitet die Übersicht in Server / Systeme; nur ohne jene
Anwendung stehen auch sie hier. Logik: firewall/bulk.py, Ablauf: infraportal/bulkedit.py.
"""

from __future__ import annotations

from typing import cast

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from ... import bulkedit
from ...bulkedit import BulkField, BulkList, Change, Row
from ...ui.kit import SessionDep
from .. import bulk
from ..models import RuleMatch, ServerRecord
from ..validation import MAX_SEARCH_LENGTH
from .context import WebContext
from .listing import LIST_FILTERS, clean_filters, search


def create_router(ctx: WebContext) -> APIRouter:
    router = APIRouter()
    repository = ctx.repository
    prefix = ctx.settings_prefix

    def choices(key: str) -> list[str]:
        return list(ctx.suggestion_store.for_forms().get(key, []))

    def found(f: dict[str, str]) -> tuple[list[ServerRecord], list[RuleMatch] | None]:
        servers, matches, _ = search(
            repository,
            f.get("q", "")[:MAX_SEARCH_LENGTH],
            clean_filters(f),
            every_server=not ctx.server_form,
        )
        return servers, matches

    def servers_list() -> BulkList:
        known: dict[int, ServerRecord] = {}

        def hits(f: dict[str, str]) -> list[tuple[int, object]]:
            servers = [s for s in found(f)[0] if s.is_client_net or not ctx.server_form]
            known.update((server.id, server) for server in servers)
            return [(server.id, server) for server in servers]

        def write(change: Change, rows: list[Row]) -> None:
            bulk.write_servers(repository.database, change, rows, known)

        return BulkList(
            "Client-Netze" if ctx.server_form else "Server",
            f"{prefix}/servers/bulk",
            f"{prefix}/",
            LIST_FILTERS,
            bulk.net_fields(choices) if ctx.server_form else bulk.server_fields(choices),
            hits,
            lambda change, item: bulk.server_item(change, cast(ServerRecord, item)),
            write,
            bulk.check,
        )

    def rules_list() -> BulkList:
        def hits(f: dict[str, str]) -> list[tuple[int, object]]:
            return [(match.rule.id, match) for match in found(f)[1] or ()]

        return BulkList(
            "Regeln",
            f"{prefix}/rules/bulk",
            f"{prefix}/",
            LIST_FILTERS,
            bulk.rule_fields(choices),
            hits,
            lambda change, item: bulk.rule_item(change, cast(RuleMatch, item)),
            lambda change, rows: bulk.write_rules(repository.database, change, rows),
        )

    @router.post("/servers/bulk", response_class=HTMLResponse)
    async def servers_bulk(request: Request, session: SessionDep) -> Response:
        return await bulkedit.run(request, session, servers_list(), ctx.render, ctx.note)

    @router.post("/rules/bulk", response_class=HTMLResponse)
    async def rules_bulk(request: Request, session: SessionDep) -> Response:
        return await bulkedit.run(request, session, rules_list(), ctx.render, ctx.note)

    return router


def fields(ctx: WebContext) -> dict[str, tuple[BulkField, ...]]:
    """Felder der beiden Leisten für die Vorlage der Übersicht."""

    def choices(key: str) -> list[str]:
        return list(ctx.suggestion_store.for_forms().get(key, []))

    servers = bulk.net_fields(choices) if ctx.server_form else bulk.server_fields(choices)
    return {"servers": servers, "rules": bulk.rule_fields(choices)}
