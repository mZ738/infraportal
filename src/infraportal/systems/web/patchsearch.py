"""Server / Systeme: Patch-Suche über alle Server und ihr Export (seit 3.59.0)."""

from __future__ import annotations

from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from ... import csvexport
from ...config import SOFTWARE_APP
from ...paging import page_url, paginate
from ...ui.kit import SessionDep, sees
from ..patchsearch import (
    SCOPE_MISSING,
    SCOPE_TITLES,
    SCOPES,
    STATUS_MISSING,
    STATUS_NOT_FOUND,
    STATUS_TITLES,
    STATUSES,
    Patch,
    PatchSummary,
    ServerPatch,
    article_of,
    in_scope,
    server_status,
)
from ..updates import STATE_TITLES
from .common import SERVER_PAGE_SIZE
from .context import SystemsContext

MAX_QUERY = 200


def create_router(ctx: SystemsContext) -> APIRouter:
    router = APIRouter()
    repository = ctx.repository
    render = ctx.render
    local_datetime = ctx.local_datetime

    def servers(article: str) -> tuple[list[ServerPatch], str]:
        """Stand des Patches an jedem Windows-Server mit Daten, die fehlenden zuerst; dazu der
        Titel des Patches."""
        found: dict[int, list[Patch]] = {}
        for row in repository.patch_rows(article):
            found.setdefault(row.system_id, []).append(row.patch)
        deployed = repository.deployed_states(article)
        titles = [p.title for patches in found.values() for p in patches if p.title]
        result: list[ServerPatch] = []
        for system in repository.list_systems():
            if system.os_family != "windows" or not system.has_report:
                continue
            status, patch = server_status(
                found.get(system.id, []),
                sccm_reported=system.patches_reported,
                hotfix_reported=system.hotfixes_reported,
            )
            state = deployed.get(system.id)
            result.append(
                ServerPatch(
                    system.id,
                    system.name,
                    system.build_label,
                    status,
                    source=patch.source if patch else "",
                    installed_on=patch.installed_on if patch else "",
                    scanned_at=patch.scanned_at if patch else None,
                    deployed=""
                    if system.id not in deployed
                    else STATE_TITLES.get(state, f"Zustand {state}")
                    if state is not None
                    else "unbekannt",
                )
            )
        result.sort(key=lambda row: (STATUSES.index(row.status), row.system.casefold()))
        return result, max(titles, key=len) if titles else ""

    def search(q: str) -> tuple[str, str, list[PatchSummary]]:
        """(Eingabe, Artikel, Treffer): Eine Nummer führt direkt zum Artikel, ein Text zur Liste
        der passenden Patches; passt genau einer, gilt er."""
        query = q.strip()[:MAX_QUERY]
        article = article_of(query)
        if not query or article:
            return query, article, []
        summaries = repository.patch_summaries(query)
        if len(summaries) == 1:
            return query, summaries[0].article, []
        return query, "", summaries

    @router.get("/patch-search", response_class=HTMLResponse)
    def patch_search(
        request: Request,
        session: SessionDep,
        q: str = "",
        status: str = "",
        show: str = "",
        page: str = "1",
    ) -> Response:
        query, article, summaries = search(q)
        if not query:
            return overview(request, session, show, page)
        rows, title = servers(article) if article else ([], "")
        counts = {name: sum(1 for row in rows if row.status == name) for name in STATUSES}
        # Installation über den SCCM-Client (Anwendung Software, seit 3.59.0): nur, wo das
        # Update bereitgestellt ist.
        installable = sum(1 for row in rows if row.deployed)
        # Seit 3.62.0: den Client neu scannen lassen, wo der Patch fehlt oder nicht genannt ist.
        rescannable = sum(1 for row in rows if row.status in (STATUS_MISSING, STATUS_NOT_FOUND))
        wanted = status if status in STATUSES else ""
        if wanted:
            rows = [row for row in rows if row.status == wanted]
        shown = paginate(len(rows), page, SERVER_PAGE_SIZE)
        base_query = {key: value for key, value in (("q", query), ("status", wanted)) if value}
        return render(
            request,
            "patch_search.html",
            session,
            query=query,
            article=article,
            kb=f"KB{article}" if article.isdigit() else article,
            patch_title=title,
            summaries=summaries,
            rows=rows[shown.start : shown.end],
            counts=counts,
            total=sum(counts.values()),
            installable=installable if sees(request, SOFTWARE_APP) else 0,
            rescan=sees(request, SOFTWARE_APP),
            rescannable=rescannable,
            software_app=SOFTWARE_APP,
            status=wanted,
            statuses=STATUSES,
            status_titles=STATUS_TITLES,
            page=shown,
            page_url=lambda number: page_url(base_query, number),
            export_url="patch-search.csv?" + urlencode(base_query),
        )

    def overview(request: Request, session: SessionDep, show: str, page: str) -> Response:
        """Ohne Suchtext (seit 3.64.0): alles, was die Server melden, zuerst das Fehlende."""
        patches = repository.patch_overview()
        scope = show if show in SCOPES else SCOPE_MISSING
        counts = {name: sum(1 for p in patches if in_scope(p, name)) for name in SCOPES}
        chosen = [p for p in patches if in_scope(p, scope)]
        shown = paginate(len(chosen), page, SERVER_PAGE_SIZE)
        base_query = {} if scope == SCOPE_MISSING else {"show": scope}
        return render(
            request,
            "patch_search.html",
            session,
            query="",
            article="",
            summaries=[],
            overview=chosen[shown.start : shown.end],
            overview_total=len(patches),
            scope=scope,
            scopes=SCOPES,
            scope_titles=SCOPE_TITLES,
            scope_counts=counts,
            page=shown,
            page_url=lambda number: page_url(base_query, number),
            export_url="patch-search.csv" + ("?" + urlencode(base_query) if base_query else ""),
        )

    @router.get("/patch-search.csv")
    def patch_search_export(
        _: SessionDep, q: str = "", status: str = "", show: str = ""
    ) -> Response:
        if not q.strip():
            scope = show if show in SCOPES else SCOPE_MISSING
            return csvexport.response(
                "patch-uebersicht.csv",
                ("Patch", "Titel", "Installiert auf", "Fehlt auf", "Bereitgestellt auf"),
                (
                    (p.kb, p.title, p.installed, p.missing, p.deployed)
                    for p in repository.patch_overview()
                    if in_scope(p, scope)
                ),
            )
        _query, article, _summaries = search(q)
        rows, title = servers(article) if article else ([], "")
        if status in STATUSES:
            rows = [row for row in rows if row.status == status]
        kb = f"KB{article}" if article.isdigit() else article
        return csvexport.response(
            "patch-suche.csv",
            (
                "Patch",
                "Titel",
                "Server",
                "Build",
                "Stand",
                "Quelle",
                "Installiert am",
                "Bewertet am",
                "Bereitstellung",
            ),
            (
                (
                    kb,
                    title,
                    row.system,
                    row.build,
                    row.status_title,
                    row.source_title,
                    row.installed_on,
                    local_datetime(row.scanned_at) if row.scanned_at else "",
                    row.deployed,
                )
                for row in rows
            ),
        )

    return router
