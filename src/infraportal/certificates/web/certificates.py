"""Übersicht, Detailseite, Bearbeiten, Archivieren, Löschen, Download und Existenzprüfung."""

from __future__ import annotations

import logging
from typing import Annotated
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Query, Request
from fastapi.responses import HTMLResponse, Response
from starlette.concurrency import run_in_threadpool

from ... import csvexport, edits, followups
from ...config import SYSTEMS_APP
from ...fielderrors import Collector, FormError
from ...integrations.azuredevops.config import parse_work_item_id
from ...paging import page_url, paginate, sort_url
from ...repository import Session
from ...ui.kit import SessionDep, recorded, sees
from ..monitoring import TargetView, common_name_suggestion
from ..repository import (
    BOOLEAN_COLUMNS,
    DEFAULT_SORT,
    FIELD_TITLES,
    METADATA_COLUMNS,
    RENEWAL_LABELS,
    SORT_KEYS,
    CertificateMetadata,
    CertificateRecord,
    require_team,
)
from ..weakness import SECURITY_FILTERS, find_weaknesses
from .common import (
    _METADATA_FORM_FIELDS,
    _SAFE_FILENAME,
    LIST_PAGE_SIZE,
    ViewerDep,
    _form_str,
    _metadata_from_form,
    _query_without,
)
from .context import WebContext

logger = logging.getLogger(__name__)


def gone(cert: CertificateRecord) -> followups.Gone:
    return followups.Gone(
        "certmanager/certificates", cert.id, cert.display_name, cert.metadata.team
    )


def form_values(cert: CertificateRecord) -> dict[str, str]:
    """Die Angaben, wie das Formular sie zeigt und abschickt."""
    shown = {name: getattr(cert.metadata, name) for name in METADATA_COLUMNS}
    return {
        **{
            name: ("1" if value else "") if name in BOOLEAN_COLUMNS else value
            for name, value in shown.items()
        },
        "ticket_id": str(cert.ticket_id or ""),
    }


def form_titles() -> dict[str, edits.Field | str]:
    """Die Felder in der Meldung zu gleichzeitigem Bearbeiten (``edits.guard``)."""
    yes_no = {
        name: edits.Field(FIELD_TITLES[name], {"1": "ja", "": "nein"}) for name in BOOLEAN_COLUMNS
    }
    return {
        **FIELD_TITLES,
        **yes_no,
        "renewal": edits.Field(FIELD_TITLES["renewal"], RENEWAL_LABELS),
        "ticket_id": "Ticket",
    }


def create_router(ctx: WebContext) -> APIRouter:
    router = APIRouter()
    firewall_server = ctx.firewall_server
    load_certificate = ctx.load_certificate
    read_form = ctx.read_form
    redirect = ctx.redirect
    render = ctx.render
    repository = ctx.repository

    @router.get("/certificates.csv")
    def certificate_export(
        _: ViewerDep,
        q: str = "",
        archived: int = 0,
        kind: str = "",
        team: str = "",
        tenants: str = "",
        status: str = "",
        system: str = "",
        applications: str = "",
        renewal: str = "",
        security: str = "",
        sort: str = DEFAULT_SORT,
        direction: Annotated[str, Query(alias="dir")] = "asc",
    ) -> Response:
        """Die Zertifikate der Übersicht mit denselben Filtern als CSV (seit 1.43.0)."""
        certificates = repository.list_certificates(
            search=q[:200],
            include_archived=archived == 1,
            filters={
                "kind": kind[:200],
                "team": team[:200],
                "tenants": tenants[:200],
                "status": status[:200],
                "system": system.strip()[:200],
                "applications": applications[:200],
                "renewal": renewal[:20],
                "security": security[:20],
            },
            sort=sort if sort in SORT_KEYS else DEFAULT_SORT,
            descending=direction == "desc",
        )
        return csvexport.response(
            "zertifikate.csv",
            (
                "Zertifikat",
                "Gültig bis",
                "Aussteller",
                "DNS-Namen",
                "Server / System",
                "Anwendung",
                "Sachgebiet",
                "Mandant",
                "Art",
                "Status",
                "Erneuerung",
                "Archiviert",
                "SHA-256",
                "Sicherheit",
            ),
            (
                (
                    c.display_name,
                    c.not_after.astimezone(ctx.settings.display_timezone).strftime(
                        "%d.%m.%Y %H:%M"
                    ),
                    c.issuer_common_name or c.issuer,
                    ", ".join(c.subject_alt_names),
                    c.metadata.system,
                    c.metadata.applications,
                    c.metadata.team,
                    c.metadata.tenants,
                    c.metadata.kind,
                    c.metadata.status,
                    c.metadata.renewal,
                    "ja" if c.archived else "nein",
                    c.fingerprint_sha256,
                    ", ".join(find_weaknesses(c).labels),
                )
                for c in certificates
            ),
        )

    @router.get("/", response_class=HTMLResponse)
    def certificate_list(
        request: Request,
        session: ViewerDep,
        q: str = "",
        archived: int = 0,
        kind: str = "",
        team: str = "",
        tenants: str = "",
        status: str = "",
        system: str = "",
        applications: str = "",
        renewal: str = "",
        security: str = "",
        sort: str = DEFAULT_SORT,
        direction: Annotated[str, Query(alias="dir")] = "asc",
        page: str = "1",
    ) -> Response:
        include_archived = archived == 1
        filters = {
            "kind": kind[:200],
            "team": team[:200],
            "tenants": tenants[:200],
            "status": status[:200],
            "system": system.strip()[:200],
            "applications": applications[:200],
            "renewal": renewal[:20],
            "security": security[:20],
        }
        if sort not in SORT_KEYS:
            sort = DEFAULT_SORT
        descending = direction == "desc"
        certificates = repository.list_certificates(
            search=q[:200],
            include_archived=include_archived,
            filters=filters,
            sort=sort,
            descending=descending,
        )
        base_query = {
            key: value
            for key, value in (
                ("q", q[:200]),
                ("archived", "1" if include_archived else ""),
                *filters.items(),
            )
            if value
        }
        # Sortiert wird in Python über alle Treffer (angezeigter Name); gerendert nur eine Seite.
        sort_query = (
            {"sort": sort, "dir": "desc" if descending else "asc"}
            if sort != DEFAULT_SORT or descending
            else {}
        )
        shown = paginate(len(certificates), page, LIST_PAGE_SIZE)
        return render(
            request,
            "list.html",
            session,
            export_url="certificates.csv?" + urlencode({**base_query, **sort_query}),
            monitor_marks=(
                ctx.monitor.certificate_marks()
                if ctx.monitor is not None and ctx.settings.monitoring.enabled
                else {}
            ),
            certificates=certificates[shown.start : shown.end],
            total=len(certificates),
            page=shown,
            page_url=lambda number: page_url({**base_query, **sort_query}, number),
            query=q[:200],
            include_archived=include_archived,
            filters=filters,
            filter_options={
                column: repository.distinct_values(column)
                for column in ("kind", "team", "tenants", "applications", "status", "renewal")
            },
            security_filters=SECURITY_FILTERS,
            sort=sort,
            default_sort=DEFAULT_SORT,
            descending=descending,
            sort_url=lambda column: sort_url(
                base_query, column, current=sort, descending=descending, default=DEFAULT_SORT
            ),
            system_reset_url=_query_without(base_query, "system"),
            filters_active=bool(base_query),
            # Zurücksetzen entfernt Suche und Filter, die Sortierung bleibt.
            reset_url="?" + urlencode(sort_query) if sort_query else "",
        )

    def fwinv_servers(systems: tuple[str, ...]) -> dict[str, dict[str, object]]:
        """Gleichnamige Server im Firewall-Management, je Name {"exists": bool, "rules": int}."""
        if firewall_server is None:
            return {}
        found = {system: firewall_server(system) for system in systems}
        return {system: server for system, server in found.items() if server is not None}

    def monitor_views(certificate_id: int) -> list[TargetView] | None:
        """Ziele der Überwachung zu diesem Zertifikat; None, wenn die Überwachung aus ist."""
        if ctx.monitor is None or not ctx.settings.monitoring.enabled:
            return None
        return ctx.monitor.views_for_certificate(certificate_id)

    @router.get("/certificates/{certificate_id}", response_class=HTMLResponse)
    def certificate_detail(
        request: Request, certificate_id: int, session: ViewerDep, chain: int = 0
    ) -> Response:
        cert = load_certificate(certificate_id)
        sees_systems = sees(request, SYSTEMS_APP)
        return render(
            request,
            "detail.html",
            session,
            cert=cert,
            found_on=ctx.repository.found_on(cert.fingerprint_sha256) if sees_systems else None,
            systems_app=SYSTEMS_APP,
            chain_count=chain if 1 < chain < 1000 else 0,
            fwinv=fwinv_servers(cert.metadata.system_list),
            targets=monitor_views(cert.id),
            cn_suggestion=common_name_suggestion(cert.subject_alt_names, cert.common_name),
        )

    def edit_page(
        request: Request,
        session: Session,
        cert: CertificateRecord,
        values: dict[str, str],
        error: FormError | None = None,
    ) -> Response:
        return render(
            request,
            "edit.html",
            session,
            cert=cert,
            values=CertificateMetadata.unvalidated(values),
            ticket_value=values.get("ticket_id", ""),
            form_seen=values.get(edits.SEEN, ""),
            error=error,
            status_code=error.status_code if error else 200,
        )

    @router.get("/certificates/{certificate_id}/edit", response_class=HTMLResponse)
    def edit_form(request: Request, certificate_id: int, session: SessionDep) -> Response:
        cert = load_certificate(certificate_id)
        return edit_page(request, session, cert, edits.marked(form_values(cert)))

    @router.post("/certificates/{certificate_id}/edit", response_class=HTMLResponse)
    async def edit(request: Request, certificate_id: int, session: SessionDep) -> Response:
        async with read_form(
            request,
            session.csrf_token,
            max_fields=_METADATA_FORM_FIELDS,
            max_part_size=128 * 1024,
        ) as form:
            raw = _metadata_from_form(form)
            raw[edits.SEEN] = _form_str(form.get(edits.SEEN))
            # Fehlt das Feld (anderes Formular), bleibt die Verknüpfung, wie sie ist.
            ticket_raw = _form_str(form.get("ticket_id")) if "ticket_id" in form else None
            if ticket_raw is not None:
                raw["ticket_id"] = ticket_raw

        def handle() -> Response:
            cert = load_certificate(certificate_id)
            errors = Collector()
            metadata = None
            with errors.field("metadata"):
                metadata = CertificateMetadata.validated(raw)
            if metadata is not None:
                with errors.field("team"):
                    require_team(metadata)
                with errors.field("system"):
                    metadata = ctx.with_fqdns(metadata, stored=cert.metadata.system_list)
            with errors.field("ticket_id"):
                ticket_id = parse_work_item_id(ticket_raw) if ticket_raw is not None else None
            try:
                errors.raise_if_any()
            except FormError as exc:
                return edit_page(request, session, cert, raw, exc)
            if metadata is None:  # nach raise_if_any nicht möglich
                raise RuntimeError("Angaben fehlen")
            try:
                with edits.guard(
                    repository.database,
                    f"certificates/{cert.id}",
                    lambda: form_values(load_certificate(certificate_id)),
                    raw,
                    form_titles(),
                    session,
                ):
                    repository.update_metadata(cert.id, metadata)
                    if ticket_raw is not None:
                        repository.set_ticket(cert.id, ticket_id)
            except edits.EditConflictError as exc:
                return edit_page(
                    request, session, load_certificate(certificate_id), exc.values, exc
                )
            if ticket_raw is not None and ticket_id != cert.ticket_id:
                logger.info(
                    "Ticket an Zertifikat %s von %s auf %s gesetzt",
                    cert.id,
                    session.user.username,
                    ticket_id or "keines",
                )
            logger.info("Angaben zu Zertifikat %s von %s geändert", cert.id, session.user.username)
            ctx.note(request, session, "Zertifikat ändern", cert.display_name)
            return redirect(f"/certificates/{cert.id}?msg=saved")

        return await run_in_threadpool(handle)

    @router.post("/certificates/{certificate_id}/archive")
    async def archive(request: Request, certificate_id: int, session: SessionDep) -> Response:
        async with read_form(request, session.csrf_token) as form:
            archived = _form_str(form.get("archived")) == "1"

        def handle() -> Response:
            cert = load_certificate(certificate_id)
            repository.set_archived(cert.id, archived)
            logger.info(
                "Zertifikat %s %s von %s",
                cert.id,
                "archiviert" if archived else "reaktiviert",
                session.user.username,
            )
            ctx.note(
                request,
                session,
                "Zertifikat archivieren" if archived else "Zertifikat reaktivieren",
                cert.display_name,
            )
            message = "archived" if archived else "restored"
            return redirect(f"/certificates/{cert.id}?msg={message}")

        return await run_in_threadpool(handle)

    @router.get("/certificates/{certificate_id}/delete", response_class=HTMLResponse)
    def delete_confirm(request: Request, certificate_id: int, session: SessionDep) -> Response:
        cert = load_certificate(certificate_id)
        return render(
            request,
            "confirm_delete.html",
            session,
            cert=cert,
            followup=followups.preview(ctx.followups, request, [gone(cert)]),
        )

    @router.post("/certificates/{certificate_id}/delete")
    async def delete(request: Request, certificate_id: int, session: SessionDep) -> Response:
        async with read_form(request, session.csrf_token):
            pass

        def handle() -> Response:
            cert = load_certificate(certificate_id)
            # Seit 3.71.0: der Eintrag in der Transaktion der Löschung.
            with recorded(ctx.note, request, session, "Zertifikat löschen", cert.display_name):
                repository.delete_certificate(cert.id)
            logger.info("Zertifikat %s von %s gelöscht", cert.id, session.user.username)
            response = redirect("/?msg=deleted")
            response.background = followups.after_delete(ctx.followups, request, [gone(cert)])
            return response

        return await run_in_threadpool(handle)

    @router.get("/certificates/{certificate_id}/download")
    def download(certificate_id: int, _: ViewerDep) -> Response:
        cert = load_certificate(certificate_id)
        stem = _SAFE_FILENAME.sub("_", cert.display_name).strip("._") or f"zertifikat-{cert.id}"
        filename = f"{stem[:80]}.pem"
        return Response(
            content=cert.pem,
            media_type="application/x-pem-file",
            headers={
                "Content-Disposition": (
                    f"attachment; filename=\"{filename}\"; filename*=UTF-8''{quote(filename)}"
                )
            },
        )

    return router
