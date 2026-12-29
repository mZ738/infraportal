"""Übersicht der Server mit Suche, Filtern und Sortierung; Export der Regeln als CSV."""

from __future__ import annotations

import ipaddress
from collections.abc import Callable
from typing import Annotated, Any
from urllib.parse import urlencode

from fastapi import APIRouter, Query, Request
from fastapi.responses import HTMLResponse, Response

from ... import csvexport
from ...paging import page_url, paginate, sort_url
from ..export import CSV_COLUMNS, rule_rows
from ..models import RuleMatch, ServerRecord
from ..repository import Repository
from ..validation import MAX_SEARCH_LENGTH, format_network, parse_search_network
from .common import _SAFE_FILENAME, LIST_PAGE_SIZE, ViewerDep, _link_addresses
from .context import WebContext

_DEFAULT_SORT = "name"


def _ip_key(value: str) -> tuple[int, int]:
    """IP-Adresse bzw. Netz numerisch (IPv4 vor IPv6); Ungültiges ans Ende."""
    try:
        network = ipaddress.ip_network(value, strict=False)
    except ValueError:
        return (9, 0)
    return (network.version, int(network.network_address))


_SORT_KEYS: dict[str, Callable[[ServerRecord], Any]] = {
    "name": lambda s: s.name.casefold(),
    "ip_address": lambda s: _ip_key(s.ip_address),
    "network": lambda s: (not s.network, _ip_key(s.network) if s.network else (0, 0)),
    "vlan": lambda s: (s.vlan is None, s.vlan or 0),
    "team": lambda s: (not s.team, s.team.casefold()),
    "products": lambda s: (not s.product_list, ", ".join(s.product_list).casefold()),
    "applications": lambda s: (
        not s.application_list,
        ", ".join(s.application_list).casefold(),
    ),
    "rules": lambda s: s.rule_count,
}


KIND_FILTERS = {"server": "Server", "netz": "Client-Netze"}
KNOWN_FILTERS = {"ja": "Bereich bekannt", "nein": "Bereich unbekannt"}
"""Seit 3.37.0: Server oder Client-Netz, und ob der Bereich eines Netzes bekannt ist."""
RULE_FILTERS = {"": "mit Regeln", "ohne": "ohne Regeln", "alle": "mit und ohne Regeln"}
"""Seit 3.70.0: Vorgabe sind Einträge mit mindestens einer Regel;
Server/Systeme legt jeden Server auch hier an, ob er Regeln hat oder nicht."""


def _matches_rules(server: ServerRecord, wanted: str) -> bool:
    if wanted == "alle":
        return True
    return (server.rule_count > 0) == (wanted != "ohne")


def _matches_filters(server: ServerRecord, filters: dict[str, str]) -> bool:
    # Ein Client-Netz hat weder Sachgebiet noch Produkte, Anwendung oder VLAN. Ein umgestellter
    # Eintrag (Update auf 3.37.0) behält seine alten Werte in der Datenbank; sie zählen nicht.
    if server.is_client_net and any(
        filters[key] for key in ("team", "product", "application", "vlan")
    ):
        return False
    if filters["kind"] == "server" and server.is_client_net:
        return False
    if filters["kind"] == "netz" and not server.is_client_net:
        return False
    if filters["known"] and (
        not server.is_client_net or server.net_known != (filters["known"] == "ja")
    ):
        return False
    if filters["team"] and server.team != filters["team"]:
        return False
    if filters["application"] and filters["application"] not in server.application_list:
        return False
    if filters["product"] and filters["product"] not in server.product_list:
        return False
    if filters["tenant"] and filters["tenant"].casefold() not in {
        t.casefold() for t in server.tenant_list
    }:
        return False
    return not filters["vlan"] or filters["vlan"] in {str(v) for v in server.vlans}


def _filter_options(servers: list[ServerRecord]) -> dict[str, list[str]]:
    """Auswahl der Filter aus allen erfassten Servern (wie die Spalten der Zertifikate).

    Sachgebiet, Produkte, Anwendung und VLAN nur von Servern, nicht von Client-Netzen (seit
    3.37.1): Ein umgestellter Eintrag behält seine alten Werte, zeigt sie aber nicht.
    """
    real = [server for server in servers if not server.is_client_net]
    teams = {server.team for server in real if server.team}
    products = {product for server in real for product in server.product_list}
    applications = {a for server in real for a in server.application_list}
    vlans = {vlan for server in real for vlan in server.vlans}
    tenants: dict[str, str] = {}
    for server in servers:
        for tenant in server.tenant_list:
            tenants.setdefault(tenant.casefold(), tenant)
    return {
        "team": sorted(teams, key=str.casefold),
        "product": sorted(products, key=str.casefold),
        "application": sorted(applications, key=str.casefold),
        "tenant": sorted(tenants.values(), key=str.casefold),
        "vlan": [str(v) for v in sorted(vlans)],
    }


LIST_FILTERS = (
    "q",
    "team",
    "product",
    "application",
    "tenant",
    "vlan",
    "kind",
    "known",
    "regeln",
)
"""Filter der Übersicht; die Sammelbearbeitung schickt sie mit (seit 3.46.0)."""


def search(
    repository: Repository, query: str, filters: dict[str, str]
) -> tuple[list[ServerRecord], list[RuleMatch] | None, list[ServerRecord]]:
    """Treffer der Übersicht: Server (nach Name), Regeln der Netzsuche (oder None) und alle
    Server für die Auswahl der Filter. Dieselbe Logik für Liste und Sammelbearbeitung."""
    servers, matches, everything, _ = search_counted(repository, query, filters)
    return servers, matches, everything


def search_counted(
    repository: Repository, query: str, filters: dict[str, str]
) -> tuple[list[ServerRecord], list[RuleMatch] | None, list[ServerRecord], tuple[int, int]]:
    """Wie :func:`search`, dazu (mit Regeln, ohne Regeln) unter den übrigen Filtern."""
    network = parse_search_network(query)
    matches: list[RuleMatch] | None = None
    if network is not None:
        servers, matches = repository.search_by_network(network)
    else:
        servers = repository.list_servers(search=query)
    everything = servers if not query else repository.list_servers()
    servers = [server for server in servers if _matches_filters(server, filters)]
    with_rules = sum(1 for server in servers if server.rule_count > 0)
    counts = (with_rules, len(servers) - with_rules)
    servers = [server for server in servers if _matches_rules(server, filters["regeln"])]
    if matches is not None and filters["tenant"]:
        # Netzsuche: auch die Regeln selbst nach Mandant filtern.
        wanted = filters["tenant"].casefold()
        matches = [m for m in matches if wanted in {x.casefold() for x in m.rule.tenant_list}]
    servers.sort(key=lambda server: server.name.casefold())
    return servers, matches, everything, counts


def clean_filters(raw: dict[str, str]) -> dict[str, str]:
    """Filter aus der Adresse bzw. dem Formular, gekürzt und nur bekannte Werte."""
    kind, known, rules = raw.get("kind", ""), raw.get("known", ""), raw.get("regeln", "")
    return {
        "team": raw.get("team", "")[:200],
        "product": raw.get("product", "")[:200],
        "application": raw.get("application", "")[:200],
        "tenant": raw.get("tenant", "")[:200],
        "vlan": raw.get("vlan", "").strip()[:4],
        "kind": kind if kind in KIND_FILTERS else "",
        "known": known if known in KNOWN_FILTERS else "",
        "regeln": rules if rules in RULE_FILTERS else "",
    }


def csv_response(repository: Repository, matches: list[RuleMatch], filename_stem: str) -> Response:
    """Regeln als CSV-Datei zum Herunterladen."""
    stem = _SAFE_FILENAME.sub("_", filename_stem).strip("._")[:80] or "export"
    return csvexport.response(
        f"firewall-regeln-{stem}.csv",
        CSV_COLUMNS,
        rule_rows(matches, repository.server_links_by_ip({match.rule.peer for match in matches})),
    )


def create_router(ctx: WebContext) -> APIRouter:
    router = APIRouter()
    render = ctx.render
    repository = ctx.repository

    @router.get("/", response_class=HTMLResponse)
    def server_list(
        request: Request,
        session: ViewerDep,
        q: str = "",
        team: str = "",
        product: str = "",
        application: str = "",
        tenant: str = "",
        vlan: str = "",
        kind: str = "",
        known: str = "",
        regeln: str = "",
        sort: str = _DEFAULT_SORT,
        direction: Annotated[str, Query(alias="dir")] = "asc",
        page: str = "1",
        rpage: str = "1",
    ) -> Response:
        """Übersicht wie im Zertifikatsinventar: Suche, Filter, sortierbare Spalten, Seiten.

        Gefiltert und sortiert wird in Python über alle Treffer; gerendert wird eine Seite.
        """
        query = q[:MAX_SEARCH_LENGTH]
        network = parse_search_network(query)
        filters = clean_filters(
            {
                "team": team,
                "product": product,
                "application": application,
                "tenant": tenant,
                "vlan": vlan,
                "kind": kind,
                "known": known,
                "regeln": regeln,
            }
        )
        servers, matches, everything, counts = search_counted(repository, query, filters)
        if sort not in _SORT_KEYS:
            sort = _DEFAULT_SORT
        descending = direction == "desc"
        servers.sort(key=_SORT_KEYS[sort], reverse=descending)
        base_query = {key: value for key, value in (("q", query), *filters.items()) if value}
        sort_query = (
            {"sort": sort, "dir": "desc" if descending else "asc"}
            if sort != _DEFAULT_SORT or descending
            else {}
        )
        shown = paginate(len(servers), page, LIST_PAGE_SIZE)
        rule_page = paginate(len(matches or ()), rpage, LIST_PAGE_SIZE)
        return render(
            request,
            "list.html",
            session,
            servers=servers[shown.start : shown.end],
            server_total=len(servers),
            net_total=sum(1 for server in servers if server.is_client_net),
            page=shown,
            page_url=lambda number: page_url(
                {**base_query, **sort_query, "rpage": rule_page.number_text}, number
            ),
            matches=(matches or [])[rule_page.start : rule_page.end]
            if matches is not None
            else None,
            match_total=len(matches or ()),
            rule_page=rule_page,
            rule_page_url=lambda number: page_url(
                {**base_query, **sort_query, "page": shown.number_text}, number, "rpage"
            ),
            network=format_network(network) if network is not None else None,
            peer_servers=repository.server_links_by_ip(_link_addresses(matches or ())),
            query=query,
            filters=filters,
            filter_options=_filter_options(everything),
            kind_filters=KIND_FILTERS,
            known_filters=KNOWN_FILTERS,
            rule_filters=RULE_FILTERS,
            rule_counts=counts,
            all_url="?" + urlencode({**base_query, **sort_query, "regeln": "alle"}),
            has_nets=any(server.is_client_net for server in everything),
            sort=sort,
            default_sort=_DEFAULT_SORT,
            descending=descending,
            sort_url=lambda column: sort_url(
                base_query, column, current=sort, descending=descending, default=_DEFAULT_SORT
            ),
            filters_active=bool(base_query),
            reset_url="?" + urlencode(sort_query) if sort_query else "",
        )

    @router.get("/export/rules.csv")
    def export_rules(_: ViewerDep, q: str = "") -> Response:
        """Alle Regeln bzw. die Regeln zur Suche (gleiche Logik wie die Übersicht)."""
        query = q[:MAX_SEARCH_LENGTH]
        network = parse_search_network(query)
        if network is not None:
            matches = repository.search_by_network(network)[1]
        elif query.strip():
            matches = repository.rule_matches(
                {server.id for server in repository.list_servers(search=query)}
            )
        else:
            matches = repository.rule_matches()
        return csv_response(repository, matches, "suche" if query.strip() else "alle")

    return router
