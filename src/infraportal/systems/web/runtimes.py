"""Server / Systeme: Laufzeiten (PHP, Java, .NET) über alle Server, Export und „geklärt“.

Seit 3.72.0. Die Seite eines Servers zeigt seine Laufzeiten im
Reiter „Anwendungen“ (``detail.py``); hier stehen die Übersicht mit Filter, ihr Export und das
Markieren eines Befunds. Schreiben darf die Rolle „Benutzer“; jede Änderung steht im
Änderungsprotokoll.
"""

from __future__ import annotations

from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from ... import csvexport
from ...alertnotes import CLEARED, AlertNote, AlertNotes
from ...db import utc_now
from ...paging import page_url, paginate
from ...ui.kit import SessionDep, posted, require_write
from ..runtime_checks import MAX_REASON, RuntimeClearedStore, branch_title
from ..runtime_support import SOURCE, SUPPORT_ENDED, SUPPORT_ENDING
from ..runtime_view import SUPPORT_FILTERS, Row, Selection, select, selection
from ..runtimes import PRODUCT_TITLES
from .common import PAGE_SIZE, PREFIX
from .context import SystemsContext

ALERT_NAMES = {SUPPORT_ENDED: "LaufzeitOhneSupport", SUPPORT_ENDING: "LaufzeitSupportEndet"}
"""Die Regeln des Monitorings zu den beiden Befunden (monitoring/rules.py)."""


def create_router(ctx: SystemsContext, store: RuntimeClearedStore, notes: AlertNotes) -> APIRouter:
    router = APIRouter()
    repository = ctx.repository
    render = ctx.render
    note = ctx.note
    local_datetime = ctx.local_datetime

    def chosen(wanted: Selection) -> tuple[list[Row], int, int]:
        """(Zeilen zur Auswahl, Server mit Meldung, davon ohne gelesene Laufzeiten)."""
        view = ctx.filtered("", "")
        names = {system.id: system.name for system in view.systems}
        rows = [
            Row(sid, names[sid], entry.runtime, entry.support)
            for sid, found in view.findings.items()
            if sid in names
            for entry in found.runtimes
        ]
        scans = repository.runtime_scans()
        reporting = [system.id for system in view.systems if system.has_report]
        picked = select(
            rows,
            # Derselbe Tag wie in den Prüfungen (checks.CheckService): der des Portals.
            today=utc_now().astimezone(ctx.settings.display_timezone).date(),
            product=wanted.product,
            below=wanted.below,
            support=wanted.support,
            days=wanted.days,
            used=wanted.used,
        )
        return picked, len(reporting), sum(1 for sid in reporting if sid not in scans)

    @router.get("/runtimes", response_class=HTMLResponse)
    def runtime_overview(
        request: Request,
        session: SessionDep,
        product: str = "",
        below: str = "",
        support: str = "",
        days: str = "",
        used: str = "",
        page: str = "1",
    ) -> Response:
        """Welche Laufzeit läuft wo, in welcher Version und mit welchem Support-Ende."""
        wanted = selection(product[:40], below[:40], support[:20], days[:10], used[:5])
        rows, reporting, unread = chosen(wanted)
        shown = paginate(len(rows), page, PAGE_SIZE)
        query = wanted.params
        return render(
            request,
            "runtimes.html",
            session,
            rows=rows[shown.start : shown.end],
            systems=len({row.system_id for row in rows}),
            wanted=wanted,
            products=PRODUCT_TITLES,
            support_filters=SUPPORT_FILTERS,
            support_ending=SUPPORT_ENDING,
            support_ended=SUPPORT_ENDED,
            reporting=reporting,
            unread=unread,
            page=shown,
            page_url=lambda number: page_url(query, number),
            export_url="runtimes.csv" + (f"?{urlencode(query)}" if query else ""),
            source=SOURCE,
        )

    @router.get("/runtimes.csv")
    def runtime_export(
        _: SessionDep,
        product: str = "",
        below: str = "",
        support: str = "",
        days: str = "",
        used: str = "",
    ) -> Response:
        wanted = selection(product[:40], below[:40], support[:20], days[:10], used[:5])
        rows, _reporting, _unread = chosen(wanted)
        return csvexport.response(
            "server-laufzeiten.csv",
            (
                "Server",
                "Laufzeit",
                "Version",
                "Hersteller",
                "Pfad",
                "Herkunft",
                "Nutzung",
                "Genutzt von",
                "Support bis",
                "Support",
                "Grundlage",
                "Quelle",
                "Zuerst gesehen",
                "Zuletzt gesehen",
            ),
            (
                (
                    row.system,
                    row.runtime.title,
                    row.runtime.version,
                    row.runtime.vendor,
                    row.runtime.path,
                    row.runtime.origin_title,
                    row.runtime.use_title,
                    row.runtime.used_by,
                    row.support.ends.isoformat() if row.support.ends else "",
                    row.support.state_title,
                    row.support.basis_title or row.support.note,
                    row.runtime.source_title,
                    local_datetime(row.runtime.first_seen) if row.runtime.first_seen else "",
                    local_datetime(row.runtime.last_seen) if row.runtime.last_seen else "",
                )
                for row in rows
            ),
        )

    @router.post("/systems/{system_id}/runtimes/clear")
    async def runtime_clear(request: Request, system_id: int, session: SessionDep) -> Response:
        """Markiert den Befund zu einem Zweig als geklärt oder öffnet ihn wieder."""
        require_write(request)
        fields = await posted(request, session, "product", "cycle", "reason", "reopen")

        def handle() -> Response:
            system = ctx.load(system_id)
            product, cycle = fields["product"][:40], fields["cycle"][:20]
            what = branch_title(product, cycle)
            target = f"{PREFIX}/systems/{system.id}"
            if fields["reopen"] == "1":
                if store.reopen(system.id, product, cycle):
                    note(request, session, "Befund wieder öffnen", f"{system.name}: {what}")
                return RedirectResponse(f"{target}?msg=cleared_off#laufzeiten", status_code=303)
            now = utc_now()
            if ctx.checks is None:
                raise StarletteHTTPException(status_code=404)
            entries = ctx.checks.assess_one(system, now).runtimes
            # Nur was gemeldet ist, als Befund zählt und nicht schon ausgenommen ist.
            states = {
                entry.support.state
                for entry in entries
                if (entry.runtime.product, entry.runtime.cycle) == (product, cycle)
                and entry.support.flagged
                and not entry.excluded
            }
            if not cycle or not states:
                raise StarletteHTTPException(status_code=404)
            state = SUPPORT_ENDED if SUPPORT_ENDED in states else SUPPORT_ENDING
            reason = " ".join(fields["reason"].split())[:MAX_REASON]
            store.mark(
                system.id, product, cycle, state, by=session.user.username, now=now, reason=reason
            )
            note(request, session, "Befund als geklärt markieren", f"{system.name}: {what}")
            # Der Alarm gilt je Server: Hinweis an seine Ziele erst, wenn kein Befund dieser Art
            # mehr offen ist.
            left = ctx.checks.assess_one(system, now)
            if not (left.runtime_ended if state == SUPPORT_ENDED else left.runtime_ending):
                notes.announce(
                    AlertNote(
                        CLEARED,
                        session.user.username,
                        alertname=ALERT_NAMES[state],
                        match={"server_id": str(system.id)},
                        reason=reason,
                    )
                )
            return RedirectResponse(f"{target}?msg=runtime_cleared#laufzeiten", status_code=303)

        return await run_in_threadpool(handle)

    return router
