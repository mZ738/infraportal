"""Seite „Liste scannen“ (seit 3.68.0): eine eingefügte Liste Host:Port einmal prüfen."""

from __future__ import annotations

import logging
import ssl
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from ...ui.kit import SessionDep
from ..certparse import CertificateParseError, parse_certificate_file
from ..monitoring import MonitorService, TargetError
from ..repository import PendingUpload
from ..scan import MAX_INPUT_CHARS, MAX_SCAN, ScanRow, parse_entries, scan
from .common import ViewerDep, _form_str, _sanitize_filename
from .context import WebContext
from .uploads import IMPORT_TTL

logger = logging.getLogger(__name__)

ACTION_WATCH = "watch"
ACTION_IMPORT = "import"


def create_router(ctx: WebContext) -> APIRouter:
    router = APIRouter()
    read_form = ctx.read_form
    render = ctx.render
    redirect = ctx.redirect
    repository = ctx.repository

    def service() -> MonitorService:
        if ctx.monitor is None or not ctx.settings.monitoring.enabled:
            raise StarletteHTTPException(status_code=404)
        return ctx.monitor

    def page(
        request: Request,
        session,
        *,
        text: str = "",
        rows: list[ScanRow] | None = None,
        errors: list[str] | None = None,
        status_code: int = 200,
    ) -> Response:
        return render(
            request,
            "scan.html",
            session,
            text=text,
            rows=rows,
            errors=errors or [],
            max_scan=MAX_SCAN,
            max_chars=MAX_INPUT_CHARS,
            config=service().settings,
            status_code=status_code,
        )

    def run(monitor: MonitorService, text: str) -> tuple[list[ScanRow], list[str]]:
        entries, errors = parse_entries(text)
        if errors and (not entries or len(entries) > MAX_SCAN):
            return [], errors
        monitored = {(t.host, t.port) for t in monitor.targets()}
        rows = scan(
            entries, monitor.check, inventory=repository.find_by_fingerprint, monitored=monitored
        )
        return rows, errors

    @router.get("/monitoring/scan", response_class=HTMLResponse)
    def scan_form(request: Request, session: ViewerDep) -> Response:
        service()
        return page(request, session)

    @router.post("/monitoring/scan", response_class=HTMLResponse)
    async def scan_run(request: Request, session: SessionDep) -> Response:
        monitor = service()
        async with read_form(
            request, session.csrf_token, max_part_size=MAX_INPUT_CHARS * 4
        ) as form:
            text = _form_str(form.get("addresses"))

        def handle() -> Response:
            rows, errors = run(monitor, text)
            if not rows:
                return page(request, session, text=text, errors=errors, status_code=400)
            ok = sum(1 for row in rows if row.ok)
            ctx.note(request, session, "Adressen scannen", f"{len(rows)} Adressen, {ok} erreichbar")
            return page(request, session, text=text, rows=rows, errors=errors)

        return await run_in_threadpool(handle)

    @router.post("/monitoring/scan/apply", response_class=HTMLResponse)
    async def scan_apply(request: Request, session: SessionDep) -> Response:
        monitor = service()
        async with read_form(
            request, session.csrf_token, max_fields=MAX_SCAN + 4, max_part_size=4096
        ) as form:
            action = _form_str(form.get("action"))
            chosen = [str(v) for v in form.getlist("endpoint")][:MAX_SCAN]
            text = _form_str(form.get("addresses"))[:MAX_INPUT_CHARS]

        def handle() -> Response:
            if action not in {ACTION_WATCH, ACTION_IMPORT}:
                raise StarletteHTTPException(status_code=400)
            entries, _errors = parse_entries(" ".join(chosen))
            if not chosen or not entries:
                rows, errors = run(monitor, text) if text else ([], [])
                return page(
                    request,
                    session,
                    text=text,
                    rows=rows or None,
                    errors=[*errors, "Bitte mindestens eine Adresse ankreuzen."],
                    status_code=400,
                )
            if action == ACTION_WATCH:
                added: list[str] = []
                for entry in entries:
                    try:
                        monitor.add_manual(
                            entry.host, entry.port, actor=session.user.username, certificate_id=None
                        )
                    except TargetError:
                        continue
                    added.append(entry.endpoint)
                ctx.note(
                    request, session, "Überwachungsziele aus Scan anlegen", ", ".join(added)[:500]
                )
                return redirect("/monitoring?msg=targets_added")
            return start_import(request, session, monitor, entries)

        return await run_in_threadpool(handle)

    def start_import(request: Request, session, monitor: MonitorService, entries) -> Response:
        """Erneut prüfen und je neuem Zertifikat einen ausstehenden Upload anlegen; danach der
        Prüfdialog wie beim Übernehmen vom Server (seit 2.17.0)."""
        rows = scan(
            entries,
            monitor.check,
            inventory=repository.find_by_fingerprint,
            monitored=set(),
        )
        tokens: list[str] = []
        seen: set[str] = set()
        for row in rows:
            if not row.ok or row.certificate_id is not None or row.fingerprint in seen:
                continue
            if not row.der:
                continue
            try:
                parsed = parse_certificate_file(ssl.DER_cert_to_PEM_cert(row.der).encode("ascii"))
            except CertificateParseError:
                logger.warning("Scan: Zertifikat von %s nicht lesbar", row.entry.endpoint)
                continue
            seen.add(row.fingerprint)
            tokens.append(
                repository.create_pending_upload(
                    session.user,
                    PendingUpload(
                        pem=parsed.certificate.pem,
                        source_filename=_sanitize_filename(f"Scan {row.entry.endpoint}"),
                        chain_count=1,
                        replaces_id=None,
                    ),
                    IMPORT_TTL,
                )
            )
        if not tokens:
            return redirect("/monitoring/scan?msg=scan_none")
        query = {"then": ",".join(tokens[1:]), "of": str(len(tokens))}
        return redirect(f"/uploads/{tokens[0]}?{urlencode(query)}")

    return router
