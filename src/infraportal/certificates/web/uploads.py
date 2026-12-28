"""Hochladen, Prüfen und Übernehmen von Zertifikaten (auch Ersetzen)."""

from __future__ import annotations

import contextlib
import logging
import re
from datetime import timedelta
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException

from ...config import SOFTWARE_APP, SYSTEMS_APP
from ...fielderrors import Collector, FormError
from ...keyhold import HOLD, HeldKey, fingerprint_key
from ...repository import Session
from ...systems import queries as system_queries
from ...systems.repositories import SystemRepository
from ...ui.kit import SessionDep, sees
from ..certparse import (
    CertificateParseError,
    ParsedCertificate,
    PasswordRequiredError,
    parse_certificate_file,
    sha1_thumbprint,
)
from ..repository import (
    CertificateMetadata,
    CertificateRecord,
    DuplicateCertificateError,
    PendingUpload,
    ReplacementError,
    require_team,
)
from .common import (
    _METADATA_FORM_FIELDS,
    _PENDING_UPLOAD_TTL,
    _form_str,
    _metadata_from_form,
    _sanitize_filename,
)
from .context import WebContext

logger = logging.getLogger(__name__)

# Seit 2.17.0: Zertifikate eines Servers nacheinander übernehmen. Die übrigen Uploads reisen als
# Liste in der Adresse und im Formular mit (nur für den hochladenden Benutzer gültig).
IMPORT_TTL = timedelta(hours=2)
MAX_IMPORT = 50
_TOKEN = re.compile(r"^[A-Za-z0-9_-]{16,128}$")


def _queue(raw: str) -> list[str]:
    items = [item for item in raw.split(",") if item][:MAX_IMPORT]
    return [item for item in items if _TOKEN.match(item)]


def _system_id(raw: str) -> int | None:
    return int(raw) if raw.isdigit() and len(raw) <= 18 else None


NO_KEY = "Für den Rollout braucht es eine .pfx/.p12-Datei mit privatem Schlüssel."
HOLD_FULL = (
    "Das Portal hält gerade zu viele Dateien für einen Rollout. Bitte in einer halben Stunde"
    " erneut hochladen oder ohne Rollout fortfahren."
)


def rollout_url(parsed: ParsedCertificate, certificate_id: int) -> str:
    """Die Seite in „Software“, die das gehaltene Zertifikat ausrollt."""
    query = {"cert": fingerprint_key(parsed.fingerprint_sha256), "certificate": certificate_id}
    return f"/{SOFTWARE_APP}/iis-certificate?{urlencode(query)}"


def create_router(ctx: WebContext) -> APIRouter:
    router = APIRouter()
    load_certificate = ctx.load_certificate
    read_form = ctx.read_form
    redirect = ctx.redirect
    render = ctx.render
    repository = ctx.repository
    settings = ctx.settings
    suggestion_store = ctx.suggestion_store

    def new_metadata_defaults() -> CertificateMetadata:
        return CertificateMetadata(status=suggestion_store.first("status"))

    def upload_page(
        request: Request,
        session: Session,
        *,
        replaces: CertificateRecord | None,
        error: str | FormError | None = None,
        status_code: int = 200,
        rollout: bool = False,
    ) -> Response:
        return render(
            request,
            "upload.html",
            session,
            replaces=replaces,
            rollout=rollout,
            error=error,
            status_code=status_code,
        )

    def server_defaults(system_id: int | None) -> CertificateMetadata:
        """Vorbelegung beim Übernehmen vom Server: Name, Sachgebiet, Produkte, Anwendung."""
        defaults = new_metadata_defaults()
        if system_id is None:
            return defaults
        found = system_queries.server_defaults(repository.database, system_id)
        if found is None:
            return defaults
        return CertificateMetadata(
            status=defaults.status,
            system=found.name,
            team=found.team,
            products=found.products,
            applications=found.applications,
        )

    def review_page(
        request: Request,
        session: Session,
        *,
        token: str,
        pending: PendingUpload,
        values: CertificateMetadata | None = None,
        error: str | FormError | None = None,
        status_code: int = 200,
        queue: list[str] | None = None,
        back: int | None = None,
        position: tuple[int, int] | None = None,
    ) -> Response:
        parsed = parse_certificate_file(pending.pem.encode("ascii")).certificate
        replaces = repository.get_certificate(pending.replaces_id) if pending.replaces_id else None
        if values is None:
            if replaces:
                values = replaces.metadata
            else:
                values = server_defaults(back) if back is not None else new_metadata_defaults()
        return render(
            request,
            "review.html",
            session,
            token=token,
            parsed=parsed,
            replaces=replaces,
            values=values,
            chain_count=pending.chain_count,
            key_discarded=pending.private_key_discarded,
            error=error,
            status_code=status_code,
            queue=",".join(queue or []),
            back=back,
            position=position,
            source=pending.source_filename,
            rollout=HOLD.get(session.user.username, parsed.fingerprint_sha256) is not None,
        )

    def pending_or_none(token: str, session: Session) -> PendingUpload | None:
        if len(token) > 128:
            return None
        return repository.get_pending_upload(token, session.user)

    @router.get("/certificates/new", response_class=HTMLResponse)
    def upload_form(request: Request, session: SessionDep) -> Response:
        return upload_page(request, session, replaces=None)

    @router.get("/certificates/{certificate_id}/replace", response_class=HTMLResponse)
    def replace_form(request: Request, certificate_id: int, session: SessionDep) -> Response:
        cert = load_certificate(certificate_id)
        if cert.replaced_by_id is not None:
            return redirect(f"/certificates/{cert.id}?msg=already_replaced")
        return upload_page(request, session, replaces=cert)

    @router.get("/certificates/{certificate_id}/rollout", response_class=HTMLResponse)
    def rollout_form(request: Request, certificate_id: int, session: SessionDep) -> Response:
        """Ein Zertifikat aus dem Inventar ausrollen: Die Datei mit Schlüssel kommt erneut,
        das Inventar hat sie nie gespeichert (seit 3.62.0)."""
        if not sees(request, SOFTWARE_APP):
            raise StarletteHTTPException(status_code=404)
        return render(request, "rollout.html", session, cert=load_certificate(certificate_id))

    @router.post("/certificates/{certificate_id}/rollout", response_class=HTMLResponse)
    async def rollout_upload(
        request: Request, certificate_id: int, session: SessionDep
    ) -> Response:
        if not sees(request, SOFTWARE_APP):
            raise StarletteHTTPException(status_code=404)
        async with read_form(
            request,
            session.csrf_token,
            max_files=1,
            max_fields=4,
            max_part_size=settings.max_upload_bytes + 1,
        ) as form:
            # Wird weder gespeichert noch geloggt; lebt nur im Arbeitsspeicher (keyhold).
            file_password = _form_str(form.get("file_password")) or None
            upload_file = form.get("file")
            has_file = isinstance(upload_file, UploadFile) and bool(upload_file.filename)
            data = (
                await upload_file.read(settings.max_upload_bytes + 1)
                if isinstance(upload_file, UploadFile) and has_file
                else b""
            )

        def handle() -> Response:
            nonlocal file_password
            cert = load_certificate(certificate_id)

            def fail(message: str, field: str = "file") -> Response:
                return render(
                    request,
                    "rollout.html",
                    session,
                    cert=cert,
                    error=FormError.one(field, message),
                    status_code=400,
                )

            if not has_file:
                return fail("Bitte die .pfx/.p12-Datei auswählen.")
            if len(data) > settings.max_upload_bytes:
                return fail(f"Die Datei ist größer als {settings.max_upload_bytes // 1024} KiB.")
            held_password = file_password or ""
            try:
                result = parse_certificate_file(data, file_password)
            except CertificateParseError as exc:
                password_problem = isinstance(exc, PasswordRequiredError) or str(exc).startswith(
                    "Das Passwort"
                )
                return fail(str(exc), "file_password" if password_problem else "file")
            finally:
                file_password = None
            if not result.private_key_discarded:
                return fail(NO_KEY)
            if result.certificate.fingerprint_sha256 != cert.fingerprint_sha256:
                return fail("Die Datei enthält ein anderes Zertifikat als dieses.")
            previous = (
                repository.get_certificate(cert.predecessor_id) if cert.predecessor_id else None
            )
            kept = HOLD.put(
                session.user.username,
                HeldKey(
                    data=data,
                    password=held_password,
                    fingerprint_sha256=cert.fingerprint_sha256,
                    thumbprint=sha1_thumbprint(cert.pem),
                    common_name=cert.common_name or "",
                    not_after=cert.not_after,
                    old_thumbprint=sha1_thumbprint(previous.pem) if previous else "",
                ),
            )
            held_password = ""
            if not kept:
                return fail(HOLD_FULL)
            return RedirectResponse(rollout_url(result.certificate, cert.id), status_code=303)

        return await run_in_threadpool(handle)

    @router.post("/certificates/preview", response_class=HTMLResponse)
    async def upload_preview(request: Request, session: SessionDep) -> Response:
        """Liest die Datei ein und öffnet den Prüfdialog; gespeichert wird erst danach."""
        async with read_form(
            request,
            session.csrf_token,
            max_files=1,
            max_fields=7,
            max_part_size=settings.max_upload_bytes + 1,
        ) as form:
            replaces_raw = _form_str(form.get("replaces_id"))
            # Nur für PKCS#12; wird weder gespeichert noch geloggt noch zurückgegeben.
            file_password = _form_str(form.get("file_password")) or None
            # Seit 3.62.0: danach auf Server ausrollen. Nur dann bleibt die Datei kurz im
            # Arbeitsspeicher (keyhold), sonst wie bisher gar nicht.
            wants_rollout = _form_str(form.get("rollout")) == "1"
            upload_file = form.get("file")
            has_file = isinstance(upload_file, UploadFile) and bool(upload_file.filename)
            filename = upload_file.filename if isinstance(upload_file, UploadFile) else None
            data = (
                await upload_file.read(settings.max_upload_bytes + 1)
                if isinstance(upload_file, UploadFile) and has_file
                else b""
            )

        def handle() -> Response:
            nonlocal file_password  # wird nach dem Parsen geleert
            rollout = wants_rollout and sees(request, SOFTWARE_APP)
            held_password = (file_password or "") if rollout else ""

            replaces: CertificateRecord | None = None
            if replaces_raw:
                if not replaces_raw.isdigit() or len(replaces_raw) > 18:
                    raise StarletteHTTPException(status_code=404)
                replaces = load_certificate(int(replaces_raw))
                if replaces.replaced_by_id is not None:
                    return redirect(f"/certificates/{replaces.id}?msg=already_replaced")

            def fail(message: str, field: str = "file") -> Response:
                return upload_page(
                    request,
                    session,
                    replaces=replaces,
                    error=FormError.one(field, message),
                    status_code=400,
                    rollout=wants_rollout,
                )

            if not has_file:
                return fail("Bitte eine Zertifikatsdatei auswählen.")
            if len(data) > settings.max_upload_bytes:
                return fail(f"Die Datei ist größer als {settings.max_upload_bytes // 1024} KiB.")
            try:
                result = parse_certificate_file(data, file_password)
            except CertificateParseError as exc:
                password_problem = isinstance(exc, PasswordRequiredError) or str(exc).startswith(
                    "Das Passwort"
                )
                return fail(str(exc), "file_password" if password_problem else "file")
            finally:
                file_password = None

            existing_id = repository.find_by_fingerprint(result.certificate.fingerprint_sha256)
            if rollout:
                if not result.private_key_discarded:
                    return fail(NO_KEY)
                if existing_id is not None:
                    old = load_certificate(existing_id).predecessor_id
                    previous = repository.get_certificate(old) if old else None
                else:
                    previous = replaces
                kept = HOLD.put(
                    session.user.username,
                    HeldKey(
                        data=data,
                        password=held_password,
                        fingerprint_sha256=result.certificate.fingerprint_sha256,
                        thumbprint=sha1_thumbprint(result.certificate.pem),
                        common_name=result.certificate.common_name or "",
                        not_after=result.certificate.not_after,
                        old_thumbprint=sha1_thumbprint(previous.pem) if previous else "",
                    ),
                )
                held_password = ""
                if not kept:
                    return fail(HOLD_FULL)
            if existing_id is not None:
                if replaces is not None and existing_id == replaces.id:
                    HOLD.drop(session.user.username, result.certificate.fingerprint_sha256)
                    return fail("Das ist dasselbe Zertifikat wie das bisherige.")
                if rollout:
                    # Schon im Inventar: nichts anzulegen, gleich zum Rollout.
                    return RedirectResponse(
                        rollout_url(result.certificate, existing_id), status_code=303
                    )
                return redirect(f"/certificates/{existing_id}?msg=duplicate")

            token = repository.create_pending_upload(
                session.user,
                PendingUpload(
                    pem=result.certificate.pem,
                    source_filename=_sanitize_filename(filename),
                    chain_count=result.total_in_file,
                    replaces_id=replaces.id if replaces else None,
                    private_key_discarded=result.private_key_discarded,
                ),
                _PENDING_UPLOAD_TTL,
            )
            return redirect(f"/uploads/{token}")

        return await run_in_threadpool(handle)

    @router.post("/import/system/{system_id}")
    async def import_from_system(request: Request, system_id: int, session: SessionDep) -> Response:
        """Ausgewählte Zertifikate eines Servers übernehmen (seit 2.17.0): je Zertifikat ein
        ausstehender Upload, dann nacheinander der Prüfdialog wie beim Hochladen."""
        async with read_form(
            request, session.csrf_token, max_fields=MAX_IMPORT + 2, max_part_size=4096
        ) as form:
            wanted = [str(v) for v in form.getlist("fingerprint")][:MAX_IMPORT]

        def handle() -> Response:
            systems = SystemRepository(repository.database)
            system = systems.get_system(system_id)
            if system is None:
                raise StarletteHTTPException(status_code=404)
            back_url = f"/{SYSTEMS_APP}/systems/{system.id}"
            chosen = set(wanted)
            tokens: list[str] = []
            for cert in systems.certificates(system.id):
                if cert.fingerprint_sha256 not in chosen or not cert.der:
                    continue
                if repository.find_by_fingerprint(cert.fingerprint_sha256) is not None:
                    continue
                try:
                    parsed = parse_certificate_file(cert.pem.encode("ascii")).certificate
                except CertificateParseError:
                    logger.warning("Zertifikat vom Server %s nicht lesbar", system.name)
                    continue
                tokens.append(
                    repository.create_pending_upload(
                        session.user,
                        PendingUpload(
                            pem=parsed.pem,
                            source_filename=_sanitize_filename(
                                f"Server {system.name}, Speicher {cert.store}"
                            ),
                            chain_count=1,
                            replaces_id=None,
                        ),
                        IMPORT_TTL,
                    )
                )
            if not tokens:
                return RedirectResponse(f"{back_url}?msg=certs_none#certificates", status_code=303)
            query = {"then": ",".join(tokens[1:]), "back": str(system.id), "of": str(len(tokens))}
            return redirect(f"/uploads/{tokens[0]}?{urlencode(query)}")

        return await run_in_threadpool(handle)

    def next_step(queue: list[str], back: int | None, total: str, message: str) -> Response:
        """Nach Speichern oder Überspringen: das nächste Zertifikat oder zurück zum Server."""
        if queue:
            query = {"then": ",".join(queue[1:]), "of": total, "msg": message}
            if back is not None:
                query["back"] = str(back)
            return redirect(f"/uploads/{queue[0]}?{urlencode(query)}")
        if back is not None:
            return RedirectResponse(
                f"/{SYSTEMS_APP}/systems/{back}?msg=certs_imported#certificates", status_code=303
            )
        # Aus dem Scan (seit 3.68.0): zurück in die Liste.
        return redirect("/?msg=added" if message == "import_saved" else "/")

    def position_of(queue: list[str], total: str) -> tuple[int, int] | None:
        if not total.isdigit() or int(total) < 2:
            return None
        count = min(int(total), MAX_IMPORT)
        return (max(1, count - len(queue)), count)

    @router.get("/uploads/{token}", response_class=HTMLResponse)
    def upload_review(request: Request, token: str, session: SessionDep) -> Response:
        pending = pending_or_none(token, session)
        if pending is None:
            return redirect("/certificates/new?msg=upload_expired")
        queue = _queue(request.query_params.get("then", ""))
        total = request.query_params.get("of", "")
        return review_page(
            request,
            session,
            token=token,
            pending=pending,
            queue=queue,
            back=_system_id(request.query_params.get("back", "")),
            position=position_of(queue, total),
        )

    @router.post("/uploads/{token}", response_class=HTMLResponse)
    async def upload_confirm(request: Request, token: str, session: SessionDep) -> Response:
        async with read_form(
            request,
            session.csrf_token,
            max_fields=_METADATA_FORM_FIELDS + 3,
            max_part_size=128 * 1024,
        ) as form:
            raw = _metadata_from_form(form)
            queue = _queue(_form_str(form.get("then")))
            back = _system_id(_form_str(form.get("back")))
            total = _form_str(form.get("of"))

        def handle() -> Response:
            pending = pending_or_none(token, session)
            if pending is None:
                return redirect("/certificates/new?msg=upload_expired")
            replaced = (
                repository.get_certificate(pending.replaces_id) if pending.replaces_id else None
            )
            # Alle Fehler auf einmal: Sachgebiet (Pflicht seit 3.45.0) und Servernamen.
            errors = Collector()
            metadata = None
            with errors.field("metadata"):
                metadata = CertificateMetadata.validated(raw)
            if metadata is not None:
                with errors.field("team"):
                    require_team(metadata)
                with errors.field("system"):
                    metadata = ctx.with_fqdns(
                        metadata, stored=replaced.metadata.system_list if replaced else ()
                    )
            try:
                errors.raise_if_any()
            except FormError as exc:
                return review_page(
                    request,
                    session,
                    token=token,
                    pending=pending,
                    values=CertificateMetadata.unvalidated(raw),
                    error=exc,
                    status_code=400,
                    queue=queue,
                    back=back,
                    position=position_of(queue, total),
                )
            parsed = parse_certificate_file(pending.pem.encode("ascii")).certificate
            try:
                certificate_id = repository.add_certificate(
                    parsed,
                    metadata=metadata,
                    source_filename=pending.source_filename,
                    created_by=session.user,
                    replaces_id=pending.replaces_id,
                )
            except DuplicateCertificateError as exc:
                repository.delete_pending_upload(token, session.user)
                HOLD.drop(session.user.username, parsed.fingerprint_sha256)
                return redirect(f"/certificates/{exc.existing_id}?msg=duplicate")
            except ReplacementError as exc:
                repository.delete_pending_upload(token, session.user)
                HOLD.drop(session.user.username, parsed.fingerprint_sha256)
                target = f"/certificates/{pending.replaces_id}" if pending.replaces_id else "/"
                logger.info("Ersetzen abgebrochen: %s", exc)
                return redirect(f"{target}?msg=already_replaced")
            repository.delete_pending_upload(token, session.user)
            logger.info(
                "Zertifikat %s (%s) von %s %s",
                certificate_id,
                parsed.fingerprint_sha256,
                session.user.username,
                f"als Ersatz für {pending.replaces_id} angelegt"
                if pending.replaces_id
                else "angelegt",
            )
            ctx.note(
                request,
                session,
                "Zertifikat ersetzen" if pending.replaces_id else "Zertifikat hinzufügen",
                parsed.common_name or parsed.fingerprint_sha256,
            )
            if queue or back is not None:
                return next_step(queue, back, total, "import_saved")
            if HOLD.get(session.user.username, parsed.fingerprint_sha256) is not None:
                # Beim Hochladen gewählt: weiter zum Rollout, die Datei liegt im Arbeitsspeicher.
                return RedirectResponse(rollout_url(parsed, certificate_id), status_code=303)
            message = "replaced" if pending.replaces_id else "added"
            suffix = f"&chain={pending.chain_count}" if pending.chain_count > 1 else ""
            return redirect(f"/certificates/{certificate_id}?msg={message}{suffix}")

        return await run_in_threadpool(handle)

    @router.post("/uploads/{token}/cancel")
    async def upload_cancel(request: Request, token: str, session: SessionDep) -> Response:
        async with read_form(request, session.csrf_token, max_fields=6) as form:
            queue = _queue(_form_str(form.get("then")))
            back = _system_id(_form_str(form.get("back")))
            total = _form_str(form.get("of"))
            skip = _form_str(form.get("skip")) == "1"

        def handle() -> Response:
            pending = pending_or_none(token, session)
            if pending is not None:
                repository.delete_pending_upload(token, session.user)
                # Eine für den Rollout gehaltene Datei geht mit dem Abbruch verloren.
                with contextlib.suppress(CertificateParseError):
                    HOLD.drop(
                        session.user.username,
                        parse_certificate_file(
                            pending.pem.encode("ascii")
                        ).certificate.fingerprint_sha256,
                    )
            if skip:
                return next_step(queue, back, total, "import_skipped")
            # Abbrechen beim Übernehmen vom Server: auch die übrigen Uploads verwerfen.
            for other in queue:
                repository.delete_pending_upload(other, session.user)
            if back is not None:
                return RedirectResponse(
                    f"/{SYSTEMS_APP}/systems/{back}#certificates", status_code=303
                )
            if pending is not None and pending.replaces_id is not None:
                return redirect(f"/certificates/{pending.replaces_id}")
            return redirect("/")

        return await run_in_threadpool(handle)

    return router
