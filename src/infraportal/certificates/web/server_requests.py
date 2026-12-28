"""CSR auf dem Windows-Server erzeugen, verfolgen und annehmen (seit 3.68.0, server_csr.py).

Ablauf: CSR-Vorlage → „Auf Server erzeugen“ (Konto mit Administratorrechten auf dem Server) →
Seite der Anforderung mit der CSR zum Einreichen → ausgestelltes Zertifikat hochladen und
„Auf Server annehmen“ → Prüfdialog wie beim Hochladen, danach steht es im Inventar.

Das Passwort lebt nur im Aufruf: nicht in der Datenbank, nicht im Protokoll, nicht in einer
Meldung. Schreiben dürfen nur Benutzer mit Schreibrecht in der Anwendung (AccessGuard).
"""

from __future__ import annotations

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException

from ... import teamscope
from ...db import utc_now
from ...systems.control import MAX_ACCOUNT, MAX_PASSWORD, ControlError
from ...team_term import TERM
from ...ui.kit import SessionDep
from ..certparse import CertificateParseError, parse_certificate_file
from ..csr import _hostname, certreq_inf, parse
from ..repository import PendingUpload
from ..requests import STATUS_ACCEPTED, STATUS_DISCARDED, CertificateRequest, RequestStore
from ..server_csr import ServerCsr, public_key_sha256
from .common import ViewerDep, _form_str, _sanitize_filename
from .context import WebContext
from .csr import FIELDS as CSR_FIELDS
from .csr import render_csr
from .uploads import IMPORT_TTL

MAX_ISSUED_BYTES = 64 * 1024


def create_router(ctx: WebContext, server: ServerCsr) -> APIRouter:
    router = APIRouter()
    store = RequestStore(ctx.repository.database)
    render = ctx.render
    redirect = ctx.redirect

    def load(request_id: int) -> CertificateRequest:
        # Größer als SQLite speichern kann: gibt es nicht (sonst OverflowError).
        found = store.get(request_id) if 0 < request_id < 2**63 else None
        if found is None:
            raise StarletteHTTPException(status_code=404)
        return found

    def page(
        request: Request,
        session,
        found: CertificateRequest,
        *,
        error: str = "",
        account: str = "",
        status_code: int = 200,
    ) -> Response:
        return render(
            request,
            "server_request.html",
            session,
            item=found,
            replaces=ctx.repository.get_certificate(found.replaces_id)
            if found.replaces_id
            else None,
            error=error,
            account=account or session.user.username,
            status_code=status_code,
        )

    # --- Erzeugen ----------------------------------------------------------------------------

    @router.post("/csr/server", response_class=HTMLResponse)
    async def create(request: Request, session: SessionDep) -> Response:
        async with ctx.read_form(request, session.csrf_token, max_fields=30) as form:
            values = {name: _form_str(form.get(name))[:4000] for name in CSR_FIELDS}
            host_raw = _form_str(form.get("system")).strip()
            team = " ".join(_form_str(form.get("team")).split())[:200]
            replaces_raw = _form_str(form.get("ersetzt"))
            account = _form_str(form.get("account")).strip()
            # Wird weder gespeichert noch geloggt; geht nur an den Server.
            password = _form_str(form.get("password"))

        def handle() -> Response:
            parsed, errors = parse(values)
            host = _hostname(host_raw)
            if host is None or "." not in host:
                errors.append("Server: bitte den vollständigen DNS-Namen angeben.")
            if not team:
                errors.append(f"{TERM.one}: bitte angeben.")
            else:
                try:
                    teamscope.check_allowed(team)
                except ValueError as exc:
                    errors.append(f"{TERM.one}: {exc}")
            if not account or len(account) > MAX_ACCOUNT:
                errors.append("Konto: bitte angeben.")
            if not password or len(password) > MAX_PASSWORD:
                errors.append("Passwort: bitte eingeben.")
            replaces_id = None
            if replaces_raw.isascii() and replaces_raw.isdigit() and len(replaces_raw) < 10:
                replaces = ctx.repository.get_certificate(int(replaces_raw))
                replaces_id = replaces.id if replaces is not None else None
            if parsed is None or errors or host is None:
                return redirect_back(errors)
            try:
                created = server.create(host, certreq_inf(parsed), account, password)
            except ControlError as exc:
                ctx.note(request, session, "CSR auf Server erzeugen", f"{host}: abgewiesen")
                return redirect_back([str(exc)])
            new_id = store.add(
                team=team,
                system=host,
                common_name=parsed.common_name,
                csr_pem=created.csr_pem,
                public_key_sha256=created.public_key_sha256,
                replaces_id=replaces_id,
                created_by=session.user.username,
                now=utc_now(),
            )
            ctx.note(
                request,
                session,
                "CSR auf Server erzeugen",
                f"{host}: {parsed.common_name} (Konto {account})",
            )
            return redirect(f"/anforderungen/{new_id}?msg=csr_created")

        def redirect_back(errors: list[str]) -> Response:
            # Zurück zur Vorlage, mit den Werten; das Passwort kommt nicht mit.
            number = int(replaces_raw) if replaces_raw.isdigit() and len(replaces_raw) < 10 else 0
            return render_csr(
                ctx,
                request,
                session,
                values,
                replaces=ctx.repository.get_certificate(number) if number else None,
                server={"system": host_raw[:300], "team": team, "account": account[:200]},
                server_errors=errors,
            )

        return await run_in_threadpool(handle)

    # --- Anforderung ansehen, annehmen, verwerfen --------------------------------------------

    @router.get("/anforderungen/{request_id}", response_class=HTMLResponse)
    def show(request: Request, request_id: int, session: ViewerDep) -> Response:
        return page(request, session, load(request_id))

    @router.get("/anforderungen/{request_id}/csr.req")
    def download(request_id: int, session: ViewerDep) -> Response:
        found = load(request_id)
        name = _sanitize_filename(f"{found.common_name}.req") or "request.req"
        return Response(
            found.csr_pem,
            media_type="application/pkcs10",
            headers={"Content-Disposition": f'attachment; filename="{name}"'},
        )

    @router.post("/anforderungen/{request_id}/annehmen", response_class=HTMLResponse)
    async def accept(request: Request, request_id: int, session: SessionDep) -> Response:
        async with ctx.read_form(
            request,
            session.csrf_token,
            max_files=1,
            max_fields=4,
            max_part_size=MAX_ISSUED_BYTES + 1,
        ) as form:
            account = _form_str(form.get("account")).strip()
            password = _form_str(form.get("password"))
            upload = form.get("file")
            data = (
                await upload.read(MAX_ISSUED_BYTES + 1)
                if isinstance(upload, UploadFile) and upload.filename
                else b""
            )

        def handle() -> Response:
            found = load(request_id)
            if not found.is_open:
                return redirect(f"/anforderungen/{found.id}")

            def fail(message: str) -> Response:
                return page(
                    request, session, found, error=message, account=account, status_code=400
                )

            if not data:
                return fail("Bitte das ausgestellte Zertifikat auswählen.")
            if len(data) > MAX_ISSUED_BYTES:
                return fail("Die Datei ist zu groß für ein Zertifikat.")
            if not account or len(account) > MAX_ACCOUNT or not password:
                return fail("Bitte Konto und Passwort angeben.")
            try:
                parsed = parse_certificate_file(data).certificate
            except CertificateParseError as exc:
                return fail(str(exc))
            issued = x509.load_pem_x509_certificate(parsed.pem.encode("ascii"))
            if public_key_sha256(issued.public_key()) != found.public_key_sha256:
                return fail(
                    "Das Zertifikat gehört nicht zu dieser Anforderung: Sein öffentlicher"
                    " Schlüssel ist ein anderer."
                )
            der = issued.public_bytes(serialization.Encoding.DER)
            try:
                thumbprint = server.accept(found.system, der, account, password)
            except ControlError as exc:
                ctx.note(
                    request,
                    session,
                    "Zertifikat auf Server annehmen",
                    f"{found.system}: abgewiesen",
                )
                return fail(str(exc))
            store.close(
                found.id,
                STATUS_ACCEPTED,
                session.user.username,
                utc_now(),
                parsed.fingerprint_sha256,
            )
            ctx.note(
                request,
                session,
                "Zertifikat auf Server annehmen",
                f"{found.system}: {found.common_name} ({thumbprint}, Konto {account})",
            )
            replaces = (
                ctx.repository.get_certificate(found.replaces_id) if found.replaces_id else None
            )
            token = ctx.repository.create_pending_upload(
                session.user,
                PendingUpload(
                    pem=parsed.pem,
                    source_filename=_sanitize_filename(f"Angenommen auf {found.system}"),
                    chain_count=1,
                    replaces_id=replaces.id
                    if replaces is not None and replaces.replaced_by_id is None
                    else None,
                ),
                IMPORT_TTL,
            )
            return redirect(f"/uploads/{token}")

        return await run_in_threadpool(handle)

    @router.post("/anforderungen/{request_id}/verwerfen", response_class=HTMLResponse)
    async def discard(request: Request, request_id: int, session: SessionDep) -> Response:
        async with ctx.read_form(request, session.csrf_token):
            pass

        def handle() -> Response:
            found = load(request_id)
            if store.close(found.id, STATUS_DISCARDED, session.user.username, utc_now()):
                ctx.note(
                    request,
                    session,
                    "Zertifikatsanforderung verwerfen",
                    f"{found.system}: {found.common_name}",
                )
            return redirect("/csr?msg=request_discarded")

        return await run_in_threadpool(handle)

    return router
