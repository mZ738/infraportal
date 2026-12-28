"""SAP: Seite eines Systems, Bearbeiten und Entfernen."""

from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from ...audit import note as audit_note
from ...db import utc_now
from ...fielderrors import FormError
from ...followups import after_delete as followup_after
from ...followups import preview as followup_preview
from ...repository import Session
from ...teams import check_team
from ...ui.kit import SessionDep, can_write, posted, recorded, require_write
from ..models import JOB_STATUS_TITLES, SapSystem, sap_time
from ..repository import MAX_DESCRIPTION, MAX_ENVIRONMENT
from .common import CLIENT, JOB_HISTORY_DAYS, PREFIX, gone, logger
from .context import SapContext


def create_router(ctx: SapContext) -> APIRouter:
    router = APIRouter()
    config, repository, audit, followups = ctx.config, ctx.repository, ctx.audit, ctx.followups
    render, servers, known = ctx.render, ctx.servers, ctx.known

    @router.get("/systems/{sid}", response_class=HTMLResponse)
    def system(request: Request, session: SessionDep, sid: str, mandant: str = "") -> Response:
        found = repository.system(known(sid))
        if found is None:
            raise StarletteHTTPException(status_code=404)
        return system_page(request, session, found, client=mandant)

    def system_page(
        request: Request,
        session: Session,
        found: SapSystem,
        *,
        error: FormError | None = None,
        values: dict[str, str] | None = None,
        client: str = "",
    ) -> Response:
        client = client if CLIENT.fullmatch(client) else ""
        abap = next((d for d in found.databases if d.has_abap), None)
        today = repository.job_day(utc_now())
        first = (today - timedelta(days=JOB_HISTORY_DAYS - 1)).isoformat()
        return render(
            request,
            "system.html",
            session,
            system=found,
            abap=abap,
            client=client,
            clients=abap.clients if abap else [],
            job_history=repository.job_history(found.id, first, client) if abap else [],
            job_failures=repository.job_failures(found.id, client) if abap else [],
            job_titles=JOB_STATUS_TITLES,
            idoc_errors=set(config.idoc_error_status),
            warn_days=config.certificate_warn_days,
            sap_time=sap_time,
            servers=servers(request, set(found.hosts)),
            # Seit 3.65.0: was auf das System verweist, steht beim Entfernen.
            followup=(
                followup_preview(followups, request, [gone(found)]) if can_write(request) else None
            ),
            max_description=MAX_DESCRIPTION,
            max_environment=MAX_ENVIRONMENT,
            values=values
            or {
                "description": found.description,
                "environment": found.environment,
                "team": found.team,
            },
            error=error,
            status_code=400 if error else 200,
        )

    @router.post("/systems/{sid}/edit")
    async def system_edit(request: Request, session: SessionDep, sid: str) -> Response:
        require_write(request)
        fields = await posted(request, session, "description", "environment", "team")

        def handle() -> Response:
            description = " ".join(fields["description"].split())
            environment = " ".join(fields["environment"].split())
            try:
                team = check_team(fields["team"])  # Pflicht seit 3.45.0
            except ValueError as exc:
                found = repository.system(known(sid))
                if found is None:
                    raise StarletteHTTPException(status_code=404) from None
                return system_page(
                    request, session, found, error=FormError.one("team", str(exc)), values=fields
                )
            if not repository.update_system(known(sid), description, environment, team):
                raise StarletteHTTPException(status_code=404)
            logger.info("SAP-System %s geändert von %s", sid, session.user.username)
            audit_note(request, audit, session.user.username, "SAP-System ändern", target=sid)
            return RedirectResponse(f"{PREFIX}/systems/{sid}?msg=saved", status_code=303)

        return await run_in_threadpool(handle)

    @router.post("/systems/{sid}/delete")
    async def system_delete(request: Request, session: SessionDep, sid: str) -> Response:
        require_write(request)
        await posted(request, session)

        def handle() -> Response:
            found = repository.system(known(sid))
            if found is None:
                raise StarletteHTTPException(status_code=404)

            def note(request: Request, session: Session, action: str, target: str) -> None:
                audit_note(request, audit, session.user.username, action, target=target)

            # Seit 3.71.0: der Eintrag in der Transaktion der Löschung. Verschwindet das
            # System zwischen Lesen und Löschen, steht er trotzdem da (sonst wie bisher 404).
            with recorded(note, request, session, "SAP-System entfernen", sid):
                deleted = repository.delete_system(found.sid)
            if not deleted:
                raise StarletteHTTPException(status_code=404)
            logger.info("SAP-System %s entfernt von %s", sid, session.user.username)
            return RedirectResponse(
                f"{PREFIX}/?msg=deleted",
                status_code=303,
                background=followup_after(followups, request, [gone(found)]),
            )

        return await run_in_threadpool(handle)

    return router
