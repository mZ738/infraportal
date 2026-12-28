"""Portprüfung (seit 3.68.0): Übersicht und „Jetzt prüfen“ je Regel (firewall/portcheck.py)."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response
from starlette.concurrency import run_in_threadpool

from ...ui.kit import SessionDep, require_write
from ..portcheck import MAX_PORTS, NIGHT_HOURS, RECHECK_HOURS, STATUS_TITLES, PortCheckService
from .common import ViewerDep, unlocked
from .context import WebContext

logger = logging.getLogger(__name__)

ORDER = ("closed", "error", "unchecked", "confirmed", "untestable")
"""Reihenfolge der Abschnitte: was Aufmerksamkeit braucht, zuerst. „offen“ fehlt: Ein offenes
Ergebnis ist immer zugleich die Bestätigung."""


def create_router(ctx: WebContext, service: PortCheckService) -> APIRouter:
    router = APIRouter()
    repository = ctx.repository

    @router.get("/ports", response_class=HTMLResponse)
    def overview(request: Request, session: ViewerDep) -> Response:
        matches = repository.rule_matches()
        checks = service.overview(matches)
        groups: dict[str, list] = {status: [] for status in ORDER}
        reasons: dict[str, int] = {}
        for match in matches:
            check = checks[match.rule.id]
            groups.setdefault(check.status, []).append((match, check))
            if not check.testable:
                reasons[check.reason] = reasons.get(check.reason, 0) + 1
        return ctx.render(
            request,
            "ports.html",
            session,
            groups=groups,
            order=ORDER,
            titles=STATUS_TITLES,
            reasons=sorted(reasons.items(), key=lambda item: (-item[1], item[0])),
            enabled=service.enabled,
            nightly=service.nightly,
            night=(NIGHT_HOURS.start, NIGHT_HOURS.stop),
            recheck_hours=RECHECK_HOURS,
            max_ports=MAX_PORTS,
        )

    @router.post("/servers/{server_id}/rules/{rule_id}/check")
    async def check_rule(
        request: Request, server_id: int, rule_id: int, session: SessionDep
    ) -> Response:
        async with ctx.read_form(request, session.csrf_token) as form:
            back = str(form.get("back", ""))

        def handle() -> Response:
            require_write(request)
            server = unlocked(ctx.load_server(server_id))
            rule = ctx.load_rule(server.id, rule_id)
            check = service.check(server, rule)
            logger.info(
                "Portprüfung Regel %s an Server %s von %s: %s",
                rule.id,
                server.id,
                session.user.username,
                check.status,
            )
            ctx.note(request, session, "Firewall-Port prüfen", f"{server.name}: Regel {rule.id}")
            message = "port_confirmed" if check.confirmed else "port_checked"
            if back == "ports":
                return ctx.redirect(f"/ports?msg={message}#rule-{rule.id}")
            return ctx.redirect(f"/servers/{server.id}?msg={message}#rule-{rule.id}")

        return await run_in_threadpool(handle)

    return router
