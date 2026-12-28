"""Kommunikationsmatrix und Netzgraph (seit 3.68.0), firewall/matrix.py."""

from __future__ import annotations

from typing import Annotated
from urllib.parse import urlencode

from fastapi import APIRouter, Query, Request
from fastapi.responses import HTMLResponse, Response

from .. import matrix as communication
from ..validation import MAX_SEARCH_LENGTH
from .common import ViewerDep
from .context import WebContext


def create_router(ctx: WebContext) -> APIRouter:
    router = APIRouter()
    repository = ctx.repository

    @router.get("/matrix", response_class=HTMLResponse)
    def matrix_page(
        request: Request,
        session: ViewerDep,
        by: Annotated[str, Query(max_length=20)] = communication.BY_TEAM,
        team: Annotated[str, Query(max_length=MAX_SEARCH_LENGTH)] = "",
        product: Annotated[str, Query(alias="produkt", max_length=MAX_SEARCH_LENGTH)] = "",
        environment: Annotated[str, Query(alias="umgebung", max_length=MAX_SEARCH_LENGTH)] = "",
        source: Annotated[str, Query(alias="von", max_length=200)] = "",
        destination: Annotated[str, Query(alias="nach", max_length=200)] = "",
        old_team: Annotated[str, Query(alias="sachgebiet", max_length=MAX_SEARCH_LENGTH)] = "",
    ) -> Response:
        if "team" not in request.query_params:
            team = old_team  # Name der Angabe bis 4.x, z. B. in Lesezeichen
        source, destination = communication.group_key(source), communication.group_key(destination)
        if by not in communication.BY_TITLES:  # auch „sachgebiet“, wie BY_TEAM bis 4.x hieß
            by = communication.BY_TEAM
        servers = repository.list_servers()
        teams = sorted({s.team for s in servers if s.team}, key=str.casefold)
        products = sorted({p for s in servers for p in s.product_list}, key=str.casefold)
        environments = sorted({s.environment for s in servers if s.environment}, key=str.casefold)
        # Filter wirken auf den Server der Regel; mehrere zusammen schränken weiter ein (seit
        # 3.68.0 Sachgebiet, Produkt und Umgebung).
        matches = repository.rule_matches()
        if team:
            matches = [m for m in matches if m.server.team == team]
        if product:
            wanted = product.casefold()
            matches = [
                m for m in matches if wanted in {p.casefold() for p in m.server.product_list}
            ]
        if environment:
            matches = [m for m in matches if m.server.environment == environment]
        checks = ctx.port_check.overview(matches) if ctx.port_check is not None else None
        statuses = {rule_id: check.status for rule_id, check in (checks or {}).items()}
        result = communication.build(
            matches, servers, by, statuses=statuses if checks is not None else None
        )
        selected = result.cell(source, destination) if source and destination else None
        labels = {e.key: e.label for e in (*result.sources, *result.destinations)}

        def link(**changes: str) -> str:
            values = {
                "by": by,
                "team": team,
                "produkt": product,
                "umgebung": environment,
                **changes,
            }
            return (
                ctx.settings_prefix
                + "/matrix?"
                + urlencode({key: value for key, value in values.items() if value})
            )

        return ctx.render(
            request,
            "matrix.html",
            session,
            matrix=result,
            graph=communication.graph(result),
            by=by,
            by_titles=communication.BY_TITLES,
            team=team,
            teams=teams,
            product=product,
            products=products,
            environment=environment,
            environments=environments,
            link=link,
            selected=selected,
            selected_labels=(labels.get(source, source), labels.get(destination, destination)),
            checks=checks,
            max_axis=communication.MAX_AXIS,
            max_nodes=communication.MAX_GRAPH_NODES,
        )

    return router
