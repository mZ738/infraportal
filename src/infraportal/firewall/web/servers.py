"""Seite eines Servers mit seinen Regeln, Client-Netze, Löschen, Existenzprüfung.

Server verwaltet Server / Systeme; ihr Formular hängt auch hier (``rulestart.form_place``). Löschen
kann man sie hier nur ohne jene Anwendung (``ctx.server_form`` leer)."""

from __future__ import annotations

import logging
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from ... import edits, followups
from ...config import CERTIFICATES_APP
from ...crosslinks import match_reason
from ...fielderrors import FormError
from ...repository import Session
from ...systems.web.server_form_return import DNS_HINTS
from ...ui.kit import SessionDep, recorded, require_write, sees
from ..models import RuleMatch, ServerRecord, overlapping_rules
from ..validation import MAX_SEARCH_LENGTH, ClientNetInput
from .common import ViewerDep, _link_addresses, require_net_create, unlocked
from .context import WebContext, server_gone
from .listing import csv_response

logger = logging.getLogger(__name__)

NET_TITLES = {
    "name": "Name",
    "address": "IP oder Netz",
    "net_type": "Art des Netzes",
    "owner": "Verantwortlich",
    "tenants": "Mandant",
    "description": "Notizen",
}
"""Die Felder in der Meldung zu gleichzeitigem Bearbeiten (``edits.guard``)."""


def create_router(ctx: WebContext) -> APIRouter:
    router = APIRouter()
    certificate_count = ctx.certificate_count
    load_server = ctx.load_server
    read_form = ctx.read_form
    redirect = ctx.redirect
    render = ctx.render
    repository = ctx.repository

    form = ctx.server_form

    # --- Client-Netze (seit 3.37.0): eigenes Formular, nur im Firewall-Management ------------

    def net_form_page(
        request: Request,
        session: Session,
        server: ServerRecord | None,
        values: ClientNetInput,
        *,
        error: ValueError | None = None,
        seen: str = "",
        status_code: int = 200,
    ) -> Response:
        return render(
            request,
            "net_form.html",
            session,
            server=server,
            values=values,
            error=error,
            form_seen=seen,
            lists=ctx.suggestion_store.for_forms(),
            form_action=ctx.settings_prefix
            + (f"/networks/{server.id}/edit" if server else "/networks/new"),
            cancel_url=ctx.settings_prefix + (f"/servers/{server.id}" if server else "/"),
            status_code=status_code,
        )

    def net_error(exc: ValueError) -> ValueError:
        """Fehler am Feld; ein Name, den es schon gibt, gehört zum Feld Name."""
        if isinstance(exc, FormError):
            return exc
        field = getattr(exc, "field", "") or "name"
        return FormError.one(field if field in ClientNetInput.FIELDS else "name", str(exc))

    @router.get("/networks/new", response_class=HTMLResponse)
    def net_new_form(request: Request, session: SessionDep) -> Response:
        require_write(request)
        require_net_create()
        return net_form_page(request, session, None, ClientNetInput())

    @router.post("/networks/new", response_class=HTMLResponse)
    async def net_create(request: Request, session: SessionDep) -> Response:
        async with read_form(request, session.csrf_token) as form:
            values = ClientNetInput.from_form(
                {name: str(form.get(name, "")) for name in ClientNetInput.FIELDS}
            )

        def handle() -> Response:
            require_net_create()
            try:
                valid = values.validated()
                server_id = repository.create_client_net(valid, session.user)
            except ValueError as exc:
                return net_form_page(
                    request, session, None, values, error=net_error(exc), status_code=400
                )
            logger.info("Client-Netz %s von %s angelegt", server_id, session.user.username)
            ctx.note(request, session, "Client-Netz anlegen", valid.name)
            return redirect(f"/servers/{server_id}?msg=net_added")

        return await run_in_threadpool(handle)

    def load_net(server_id: int) -> ServerRecord:
        server = load_server(server_id)
        if not server.is_client_net:
            raise StarletteHTTPException(status_code=404)
        return unlocked(server)

    def net_values(values: ClientNetInput) -> dict[str, str]:
        return {name: getattr(values, name) for name in ClientNetInput.FIELDS}

    @router.get("/networks/{server_id}/edit", response_class=HTMLResponse)
    def net_edit_form(request: Request, server_id: int, session: SessionDep) -> Response:
        require_write(request)
        server = load_net(server_id)
        seen = edits.mark(net_values(server.as_net_input()))
        return net_form_page(request, session, server, server.as_net_input(), seen=seen)

    @router.post("/networks/{server_id}/edit", response_class=HTMLResponse)
    async def net_edit(request: Request, server_id: int, session: SessionDep) -> Response:
        async with read_form(request, session.csrf_token) as form:
            values = ClientNetInput.from_form(
                {name: str(form.get(name, "")) for name in ClientNetInput.FIELDS}
            )
            seen = str(form.get(edits.SEEN, ""))

        def handle() -> Response:
            server = load_net(server_id)
            try:
                valid = values.validated()
                with edits.guard(
                    repository.database,
                    f"firewall/networks/{server.id}",
                    lambda: net_values(load_net(server_id).as_net_input()),
                    {**net_values(values), edits.SEEN: seen},
                    NET_TITLES,
                    session,
                ):
                    if not repository.update_client_net(server.id, valid):
                        raise StarletteHTTPException(status_code=404)
            except edits.EditConflictError as exc:
                return net_form_page(
                    request,
                    session,
                    load_net(server_id),
                    ClientNetInput.from_form(exc.values),
                    error=exc,
                    seen=exc.values[edits.SEEN],
                    status_code=exc.status_code,
                )
            except ValueError as exc:
                return net_form_page(
                    request,
                    session,
                    server,
                    values,
                    error=net_error(exc),
                    seen=seen,
                    status_code=400,
                )
            logger.info("Client-Netz %s von %s geändert", server.id, session.user.username)
            ctx.note(request, session, "Client-Netz ändern", valid.name)
            return redirect(f"/servers/{server.id}?msg=net_saved")

        return await run_in_threadpool(handle)

    def server_detail_page(
        request: Request,
        session: Session | None,
        server: ServerRecord,
        *,
        status_code: int = 200,
    ) -> Response:
        rules = repository.list_rules(server.id)
        direct, via_network = repository.rules_referencing(server)
        addresses = {rule.peer for rule in rules} | set(server.ip_addresses)
        addresses |= _link_addresses([*direct, *via_network])
        # Überwachungsziele dieses Servers (seit 1.28.0), nur für Benutzer mit Zugang zum
        # Zertifikatsinventar. Ein Client-Netz hat keine (seit 3.37.0).
        sees_certificates = sees(request, CERTIFICATES_APP)
        monitoring = None
        if ctx.monitor_views is not None and sees_certificates and not server.is_client_net:
            monitoring = [
                (view, reason)
                for view in ctx.monitor_views()
                if (
                    reason := match_reason(
                        view.target.host, view.target.address, server.name, server.ip_addresses
                    )
                )
            ]
        return render(
            request,
            "server_detail.html",
            session,
            server=server,
            rules=rules,
            overlaps=overlapping_rules(rules),
            referencing=(direct, via_network),
            peer_servers=repository.server_links_by_ip(addresses),
            certinv_count=(
                certificate_count(server.name)
                if certificate_count and not server.is_client_net
                else None
            ),
            monitoring=monitoring,
            system=None if server.is_client_net else system_view(server),
            dns_hint=DNS_HINTS.get(request.query_params.get("dns", "")),
            tickets_enabled=ctx.tickets is not None,
            pending_tickets=(
                repository.pending_rule_tickets(server.id) if ctx.tickets is not None else []
            ),
            port_checks=(
                ctx.port_check.overview([RuleMatch(server, rule) for rule in rules])
                if ctx.port_check is not None
                else None
            ),
            reviews=ctx.reviews.reviews(rules) if ctx.reviews is not None else {},
            status_code=status_code,
        )

    def system_view(server: ServerRecord) -> dict[str, object] | None:
        """Gemeldete Adressen des gleichnamigen Systems und was davon am Server fehlt."""
        reported = ctx.system_addresses(server.name) if ctx.system_addresses else []
        if not reported:
            return None
        known = set(server.ip_addresses)
        return {
            "addresses": [ip for ip, _ in reported],
            "missing": [ip for ip, _ in reported if ip not in known],
            "extra": [ip for ip in server.ip_addresses if ip not in {ip for ip, _ in reported}],
        }

    @router.get("/servers/lookup")
    def server_lookup(_: ViewerDep, name: str = "") -> Response:
        """Sprungadresse für Querverweise (certinv): Server nach Name, sonst Suche."""
        name = name.strip()[:MAX_SEARCH_LENGTH]
        server_id = repository.find_server_id_by_name(name)
        if server_id is not None:
            return redirect(f"/servers/{server_id}")
        if not name:
            return redirect("/")
        return redirect("/?" + urlencode({"q": name, "msg": "lookup_not_found"}))

    @router.get("/servers/{server_id}", response_class=HTMLResponse)
    def server_detail(request: Request, server_id: int, session: ViewerDep) -> Response:
        return server_detail_page(request, session, load_server(server_id))

    @router.get("/servers/{server_id}/rules.csv")
    def export_server_rules(server_id: int, _: ViewerDep) -> Response:
        server = load_server(server_id)
        return csv_response(repository, repository.rule_matches({server.id}), server.name)

    def deletable(server_id: int) -> ServerRecord:
        """Client-Netze löscht man hier; einen Server nur, wenn Server / Systeme aus ist."""
        server = unlocked(load_server(server_id))
        if form and not server.is_client_net:
            raise StarletteHTTPException(status_code=404)
        return server

    @router.get("/servers/{server_id}/delete", response_class=HTMLResponse)
    def server_delete_confirm(request: Request, server_id: int, session: SessionDep) -> Response:
        server = deletable(server_id)
        gone = server_gone(server, repository.list_rules(server.id))
        return render(
            request,
            "confirm_delete.html",
            session,
            server=server,
            followup=followups.preview(ctx.followups, request, gone),
        )

    @router.post("/servers/{server_id}/delete")
    async def server_delete(request: Request, server_id: int, session: SessionDep) -> Response:
        async with read_form(request, session.csrf_token):
            pass

        def handle() -> Response:
            server = deletable(server_id)
            # Namen vorher lesen: Mit dem Server verschwinden auch seine Regeln.
            gone = server_gone(server, repository.list_rules(server.id))
            # Seit 3.71.0: der Eintrag in der Transaktion der Löschung.
            with recorded(
                ctx.note,
                request,
                session,
                "Client-Netz löschen" if server.is_client_net else "Server löschen",
                f"{server.name} mit {server.rule_count} Regel(n)",
            ):
                repository.delete_server(server.id)
            logger.info(
                "Server %s (%s) mit %d Regel(n) von %s gelöscht",
                server.id,
                server.ip_address,
                server.rule_count,
                session.user.username,
            )
            response = redirect(
                "/?msg=net_deleted" if server.is_client_net else "/?msg=server_deleted"
            )
            response.background = followups.after_delete(ctx.followups, request, gone)
            return response

        return await run_in_threadpool(handle)

    return router
