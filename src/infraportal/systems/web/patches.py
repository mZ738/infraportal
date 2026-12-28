"""Server / Systeme: Übersicht „Patch-Stand“ und ihr Export (seit 2.1.0)."""

from __future__ import annotations

from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from ... import csvexport
from ...db import utc_now
from ...paging import page_url, paginate
from ...ui.kit import SessionDep
from ..health import Health
from ..models import SystemRecord
from ..patchstate import STATE_TITLES, STATES
from ..updates import UpdateCount
from .common import SERVER_PAGE_SIZE
from .context import SystemsContext


def create_router(ctx: SystemsContext) -> APIRouter:
    router = APIRouter()
    repository = ctx.repository
    health = ctx.health
    render = ctx.render
    local_datetime = ctx.local_datetime

    def rows(state: str) -> tuple[list[tuple[SystemRecord, Health]], dict[str, int]]:
        """Server mit ihrem Stand, die dringenden zuerst; dazu die Zahl je Stand."""
        systems = repository.list_systems()
        assessed = health.assess(systems, utc_now())
        pairs = [(system, assessed[system.id]) for system in systems]
        counts = {name: sum(1 for _, h in pairs if h.patch.state == name) for name in STATES}
        if state in STATES:
            pairs = [pair for pair in pairs if pair[1].patch.state == state]
        pairs.sort(key=lambda pair: (STATES.index(pair[1].patch.state), pair[0].name.casefold()))
        return pairs, counts

    @router.get("/patches", response_class=HTMLResponse)
    def patch_overview(
        request: Request, session: SessionDep, state: str = "", page: str = "1"
    ) -> Response:
        wanted = state if state in STATES else ""
        pairs, counts = rows(wanted)
        updates = repository.update_counts(utc_now())
        shown = paginate(len(pairs), page, SERVER_PAGE_SIZE)
        base_query = {"state": wanted} if wanted else {}
        return render(
            request,
            "patches.html",
            session,
            rows=pairs[shown.start : shown.end],
            counts=counts,
            # Seit 3.59.0: offene Updates aus dem SCCM-Client; die Spalte nur, wenn ein Server
            # sie meldet.
            updates=updates,
            no_updates=UpdateCount(),
            with_updates=any(system.updates_reported for system, _ in pairs),
            total=sum(counts.values()),
            state=wanted,
            states=STATES,
            state_titles=STATE_TITLES,
            page=shown,
            page_url=lambda number: page_url(base_query, number),
            export_url="patches.csv" + ("?" + urlencode(base_query) if base_query else ""),
            grace_days=health.settings.patch_grace_days,
            uptime_warn_days=health.settings.uptime_warn_days,
        )

    @router.get("/patches.csv")
    def patch_export(_: SessionDep, state: str = "") -> Response:
        pairs, _counts = rows(state if state in STATES else "")
        updates = repository.update_counts(utc_now())

        def row(system: SystemRecord, condition: Health) -> tuple[object, ...]:
            patch = condition.patch
            return (
                system.name,
                system.os_label,
                system.build_label,
                patch.top_revision if patch.top_revision is not None else "",
                system.last_update,
                ""
                if system.reboot_pending is None
                else ("ja" if system.reboot_pending else "nein"),
                local_datetime(system.last_boot) if system.last_boot else "",
                patch.uptime_days if patch.uptime_days is not None else "",
                updates.get(system.id, UpdateCount()).total if system.updates_reported else "",
                patch.title,
                " ".join(patch.reasons),
            )

        return csvexport.response(
            "patch-stand.csv",
            (
                "Server",
                "Betriebssystem",
                "Build",
                "Höchste Revision des Builds",
                "Letztes Update",
                "Neustart ausstehend",
                "Letzter Neustart",
                "Laufzeit Tage",
                "Offene Updates (SCCM)",
                "Stand",
                "Begründung",
            ),
            (row(system, condition) for system, condition in pairs),
        )

    return router
