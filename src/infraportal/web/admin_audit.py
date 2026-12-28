"""Verwaltung: Änderungsprotokoll."""

from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from ..audit import AuditFilter
from ..dates import field_day
from ..fielderrors import Collector, FormError
from ..paging import page_url, paginate
from ..people import names
from .common import _AUDIT_PAGE_SIZE, _day_start
from .context import PortalContext


def create_router(ctx: PortalContext) -> APIRouter:
    router = APIRouter()
    settings = ctx.settings
    audit = ctx.audit
    admin_session = ctx.admin_session
    render = ctx.render
    login_redirect = ctx.login_redirect

    @router.get("/admin/audit", response_class=HTMLResponse)
    def admin_audit(request: Request) -> Response:
        session = admin_session(request)
        if session is None:
            return login_redirect("/admin/audit")
        params = request.query_params
        # Filter seit 1.24.0: Benutzer, Zeitraum, Ergebnis und
        # Freitext in Aktion und Ziel; Seiten wie in den übrigen Listen.
        values = {
            "actor": params.get("actor", "").strip()[:64],
            # Seit 3.41.1 TT.MM.JJJJ; alte Links mit JJJJ-MM-TT zeigt das Feld umgerechnet.
            "since": field_day(params.get("since", "").strip()[:10]),
            "until": field_day(params.get("until", "").strip()[:10]),
            "outcome": params.get("outcome", "").strip()[:40],
            "q": params.get("q", "").strip()[:100],
        }
        errors = Collector()
        since = until = None
        with errors.field("since"):
            since = _day_start(values["since"], settings.display_timezone)
        with errors.field("until"):
            last_day = _day_start(values["until"], settings.display_timezone)
            until = last_day + timedelta(days=1) if last_day is not None else None
            if since is not None and until is not None and until <= since:
                raise ValueError("Bis liegt vor Von.")
        filters = AuditFilter(
            actor=values["actor"],
            named=names(ctx.database).accounts_named(values["actor"]),
            since=since,
            until=until,
            outcome=values["outcome"],
            text=values["q"],
        )
        total = audit.count(filters)
        current = paginate(total, params.get("page"), _AUDIT_PAGE_SIZE)
        base = {key: value for key, value in values.items() if value}
        return render(
            request,
            "admin_audit.html",
            session,
            active="audit",
            admin_tab="audit",
            entries=audit.entries(filters=filters, limit=_AUDIT_PAGE_SIZE, offset=current.start),
            values=values,
            outcomes=audit.outcomes(),
            page=current,
            page_url=lambda number: "/admin/audit" + page_url(base, number),
            filters_active=bool(base),
            error=FormError(errors.errors) if errors.errors else None,
            status_code=400 if errors.errors else 200,
            retention_days=settings.audit_retention_days,
            # Seit 3.67.0: Hash-Kette auf Knopfdruck nachrechnen (GET, ändert nichts).
            chain=audit.verify() if params.get("kette") == "1" else None,
            chain_query=page_url({**base, "kette": "1"}, 1),
        )

    return router
