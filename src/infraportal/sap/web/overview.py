"""SAP: Übersicht der Systeme und ihr CSV-Export."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from ... import csvexport
from ...db import utc_now
from ...ui.kit import SessionDep
from ..models import LEVEL_TITLES
from .context import SapContext


def create_router(ctx: SapContext) -> APIRouter:
    router = APIRouter()
    config, repository = ctx.config, ctx.repository
    render, servers, local_datetime = ctx.render, ctx.servers, ctx.local_datetime

    @router.get("/", response_class=HTMLResponse)
    def overview(request: Request, session: SessionDep, q: str = "", only: str = "") -> Response:
        now = utc_now()
        query = q.strip()[:100].casefold()
        systems = [
            system
            for system in repository.systems()
            if not query
            or query in system.sid.casefold()
            or query in system.description.casefold()
            or query in system.environment.casefold()
            or any(query in host for host in system.hosts)
        ]
        if only == "problem":
            systems = [s for s in systems if s.level(now, config) not in ("ok", "none")]
        hosts = {host for system in systems for host in system.hosts}
        return render(
            request,
            "overview.html",
            session,
            systems=systems,
            query=q.strip()[:100],
            only=only,
            servers=servers(request, hosts),
        )

    @router.get("/systems.csv")
    def export(_: SessionDep) -> Response:
        now = utc_now()
        return csvexport.response(
            "sap-datenbanken.csv",
            (
                "SID",
                "Beschreibung",
                "Umgebung",
                "Datenbank",
                "Art",
                "Host",
                "Version",
                "Zustand",
                "Auffälligkeiten",
                "Offene Meldungen",
                "Letzter Bericht",
                "Zulieferer",
            ),
            (
                (
                    system.sid,
                    system.description,
                    system.environment,
                    database.label,
                    database.kind_title,
                    database.host,
                    database.version,
                    LEVEL_TITLES[database.level(now, config)],
                    "; ".join(f"{c.title}: {c.text}" for c in database.problems(now, config)),
                    len(database.alerts),
                    local_datetime(database.reported_at),
                    database.collector,
                )
                for system in repository.systems()
                for database in system.databases
            ),
        )

    return router
