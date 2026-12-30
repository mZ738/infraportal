"""Server / Systeme: Seite „Verbindungen“ mit Netzgraph, Liste und Export.

Der gleichnamige Reiter auf der Seite eines Servers liest über :func:`network_for` dieselben
Daten (``detail.py``); das Formular der gepflegten Verbindungen steht in ``connection_form.py``.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection
from dataclasses import dataclass
from typing import Annotated
from urllib.parse import urlencode

from fastapi import APIRouter, Query, Request
from fastapi.responses import HTMLResponse, Response

from ... import csvexport
from ...config import FIREWALL_APP, MONITORING_APP, SAP_APP
from ...paging import page_url, paginate
from ...ui.kit import SessionDep, may_write_in, sees
from ..connection_graph import (
    MAX_EDGES,
    MAX_NODES,
    SCOPE_DIRECT,
    SCOPE_ONLY,
    SCOPE_TWO,
    SCOPES,
    in_scope,
    layout,
)
from ..connections import Connection, Network, load, match_names
from .common import PAGE_SIZE, PREFIX
from .context import SystemsContext

ONLY_MISSING = "ohne-regel"
MAX_FILTER = 200
EVIDENCE_LIMIT = 5
"""So viele Belege nennt eine Zeile einzeln; der Export nennt alle."""
PANEL_LIMIT = 50


@dataclass(frozen=True)
class Wanted:
    """Was die Adresse der Seite auswählt."""

    product: str = ""
    environment: str = ""
    tenant: str = ""
    team: str = ""
    server: str = ""
    scope: str = SCOPE_DIRECT
    missing: bool = False

    @property
    def active(self) -> bool:
        """Ob ein Filter die Server eingrenzt; erst dann gibt es einen Graphen."""
        return bool(self.product or self.environment or self.tenant or self.team or self.server)

    @property
    def params(self) -> dict[str, str]:
        found = {
            "produkt": self.product,
            "umgebung": self.environment,
            "mandant": self.tenant,
            "team": self.team,
            "server": self.server,
            "umfang": self.scope if self.active and self.scope != SCOPE_DIRECT else "",
            "nur": ONLY_MISSING if self.missing else "",
        }
        return {key: value for key, value in found.items() if value}

    @property
    def scope_titles(self) -> dict[str, str]:
        others = self.environment or self.tenant or self.team or self.server
        only_product = self.product and not others
        return {
            SCOPE_ONLY: "nur das Produkt" if only_product else "nur die gewählten Server",
            SCOPE_DIRECT: "direkte Gegenstellen",
            SCOPE_TWO: "zwei Schritte weit",
        }


Text = Annotated[str, Query(max_length=MAX_FILTER)]


def network_for(ctx: SystemsContext, request: Request, only: int | None = None) -> Network:
    """Die Verbindungen, die der Benutzer sehen darf: Regeln und Abgleich nur mit Zugang zum
    Firewall-Management, „Hängt ab von“ nur mit Zugang zum Monitoring, HANA nur mit SAP."""
    sap = ctx.sap_links() if ctx.sap_links is not None and sees(request, SAP_APP) else []
    return load(
        ctx.repository.database,
        ctx.akte.connections,
        with_rules=sees(request, FIREWALL_APP),
        with_parents=ctx.reachability is not None and sees(request, MONITORING_APP),
        sap=sap,
        only=only,
    )


def view_context(request: Request) -> dict[str, object]:
    """Was die Bausteine in ``_connections.html`` brauchen."""
    return {
        "rules_app": FIREWALL_APP if sees(request, FIREWALL_APP) else "",
        "may_add_rule": sees(request, FIREWALL_APP) and may_write_in(request, FIREWALL_APP),
        "evidence_limit": EVIDENCE_LIMIT,
    }


def _wanted(
    product: str,
    environment: str,
    tenant: str,
    team: str,
    server: str,
    scope: str,
    only: str,
) -> Wanted:
    return Wanted(
        " ".join(product.split()),
        " ".join(environment.split()),
        " ".join(tenant.split()),
        " ".join(team.split()),
        " ".join(server.split()),
        scope if scope in SCOPES else SCOPE_DIRECT,
        only == ONLY_MISSING,
    )


def _chosen(network: Network, wanted: Wanted) -> set[str]:
    """Kennungen der Server, auf die der Filter passt."""
    product, team = wanted.product.casefold(), wanted.team.casefold()
    environment, tenant = wanted.environment.casefold(), wanted.tenant.casefold()
    names = {
        key: item.name
        for key, item in network.servers.items()
        if (not product or product in {p.casefold() for p in item.products})
        and (not environment or item.environment.casefold() == environment)
        and (not tenant or tenant in {t.casefold() for t in item.tenants})
        and (not team or item.team.casefold() == team)
    }
    return match_names(names, wanted.server)


def _select(network: Network, wanted: Wanted, core: Collection[str]) -> list[Connection]:
    items = network.connections
    if wanted.active:
        items = in_scope(items, core, wanted.scope)
    if wanted.missing:
        items = [item for item in items if item.missing]
    return items


def _products(network: Network) -> list[tuple[str, int, int]]:
    """Je Produkt: Zahl der Server und der Verbindungen, die einen davon berühren."""
    servers: Counter[str] = Counter()
    links: Counter[str] = Counter()
    for item in network.servers.values():
        servers.update(set(item.products))
    for connection in network.connections:
        touched: set[str] = set()
        for key in connection.key:
            if key in network.servers:
                touched.update(network.servers[key].products)
        links.update(touched)
    return [(name, servers[name], links[name]) for name in sorted(servers, key=str.casefold)]


def _choices(values: Collection[str]) -> list[str]:
    return sorted({value for value in values if value}, key=str.casefold)


def create_router(ctx: SystemsContext) -> APIRouter:
    router = APIRouter()

    @router.get("/connections", response_class=HTMLResponse)
    def connection_overview(
        request: Request,
        session: SessionDep,
        produkt: Text = "",
        umgebung: Text = "",
        mandant: Text = "",
        team: Text = "",
        server: Text = "",
        umfang: Text = "",
        nur: Text = "",
        knoten: Annotated[str, Query(max_length=300)] = "",
        page: Annotated[str, Query(max_length=20)] = "1",
    ) -> Response:
        """Filter, Netzgraph und die Liste der Verbindungen; ohne Filter die Produkte."""
        wanted = _wanted(produkt, umgebung, mandant, team, server, umfang, nur)
        network = network_for(ctx, request)
        core = _chosen(network, wanted) if wanted.active else set()
        rows = _select(network, wanted, core)
        graph = None
        if core:
            shown = core
            if wanted.missing:
                shown = {key for item in rows for key in item.key if key in core}
            graph = layout([network.parties[key] for key in shown], rows) if shown else None
        selected = network.parties.get(knoten) if knoten else None
        links = network.of(selected.key) if selected is not None else []
        paging = paginate(len(rows), page, PAGE_SIZE)
        query = wanted.params
        servers = network.servers.values()

        def link(**changes: str) -> str:
            values = {**query, **changes}
            return f"{PREFIX}/connections?" + urlencode({k: v for k, v in values.items() if v})

        return ctx.render(
            request,
            "connections.html",
            session,
            wanted=wanted,
            network=network,
            products=_products(network) if not wanted.active else [],
            product_choices=_choices({p for item in servers for p in item.products}),
            environment_choices=_choices({item.environment for item in servers}),
            tenant_choices=_choices({t for item in servers for t in item.tenants}),
            team_choices_shown=_choices({item.team for item in servers}),
            server_choices=_choices({item.name for item in servers}),
            core=core,
            outside=len({key for item in rows for key in item.key} - core) if core else 0,
            graph=graph,
            selected=selected,
            selected_out=[item for item in links if selected and item.source.key == selected.key],
            selected_in=[item for item in links if selected and item.target.key == selected.key],
            selected_keys={key for item in links for key in item.key},
            known_servers=network.servers_in(selected) if selected is not None else [],
            panel_limit=PANEL_LIMIT,
            link=link,
            rows=rows[paging.start : paging.end],
            missing_total=sum(1 for item in rows if item.missing),
            page=paging,
            page_url=lambda number: page_url(query, number),
            export_url="connections.csv" + (f"?{urlencode(query)}" if query else ""),
            only_missing=ONLY_MISSING,
            max_nodes=MAX_NODES,
            max_edges=MAX_EDGES,
            cx=view_context(request),
        )

    @router.get("/connections.csv")
    def connection_export(
        request: Request,
        _: SessionDep,
        produkt: Text = "",
        umgebung: Text = "",
        mandant: Text = "",
        team: Text = "",
        server: Text = "",
        umfang: Text = "",
        nur: Text = "",
    ) -> Response:
        """Je Beleg eine Zeile, mit demselben Filter wie die Seite."""
        wanted = _wanted(produkt, umgebung, mandant, team, server, umfang, nur)
        network = network_for(ctx, request)
        rows = _select(network, wanted, _chosen(network, wanted) if wanted.active else set())
        return csvexport.response(
            "server-verbindungen.csv",
            (
                "Von",
                "Art (von)",
                "Nach",
                "Art (nach)",
                "Grundlage",
                "Protokoll",
                "Ports",
                "Angaben",
                "Abgleich",
            ),
            (
                (
                    item.source.name,
                    item.source.kind_title,
                    item.target.name,
                    item.target.kind_title,
                    evidence.title,
                    evidence.protocol.upper(),
                    evidence.ports,
                    evidence.text,
                    item.check_title,
                )
                for item in rows
                for evidence in item.evidence
            ),
        )

    return router
