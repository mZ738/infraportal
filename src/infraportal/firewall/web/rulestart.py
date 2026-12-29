"""„Regeln anlegen“: einen vorhandenen Server wählen, dann weiter zu seinen Regeln.

Fehlen dem gewählten Server Stammdaten oder eine Adresse, geht es gleich ins Formular des Servers
(``serverform.py``, unter der Adresse dieser Anwendung) und nach dem Speichern weiter zu den Regeln.
Ohne Schreibrecht in Server / Systeme steht stattdessen da, was fehlt.
"""

from __future__ import annotations

from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from ...config import FIREWALL_APP, SYSTEMS_APP
from ...systems.repositories import SystemRepository
from ...systems.web.server_form_return import BACK_FIREWALL
from ...ui.kit import SessionDep, may_write_in, require_write
from ..models import ServerRecord
from .context import WebContext
from .serverform import FormPlace

MISSING_ADDRESS = "address"
MISSING_RECORD = "record"
UNKNOWN = "unknown"


def form_place(prefix: str, *, system_fields: bool) -> FormPlace:
    """Das Serverformular in dieser Anwendung. ``back=firewall`` heißt: aus „Regeln anlegen“."""

    def saved_url(server_id: int, _system: int | None, back: str, message: str, hint: str) -> str:
        page = "/rules/edit" if back == BACK_FIREWALL else ""
        dns = f"&dns={hint}" if hint else ""
        return f"{prefix}/servers/{server_id}{page}?msg={message}{dns}"

    def cancel_url(server: ServerRecord | None, _system: int | None, back: str) -> str:
        if back == BACK_FIREWALL:
            return f"{prefix}/rules/new"
        return f"{prefix}/servers/{server.id}" if server else f"{prefix}/"

    return FormPlace(
        prefix=prefix,
        saved_url=saved_url,
        cancel_url=cancel_url,
        system_fields=system_fields,
        hints={
            BACK_FIREWALL: "Regeln brauchen einen Server mit IP-Adresse. Nach dem Speichern geht es"
            " mit den Regeln weiter."
        },
    )


def create_router(ctx: WebContext) -> APIRouter:
    router = APIRouter()
    repository = ctx.repository
    systems = SystemRepository(repository.database)
    suffixes = ctx.settings.dns_search_suffixes
    owner_app = SYSTEMS_APP if ctx.server_form else FIREWALL_APP

    def form_url(path: str, **query: object) -> str:
        return f"{ctx.settings_prefix}/servers/{path}?" + urlencode(
            {**query, "back": BACK_FIREWALL}
        )

    def names() -> list[str]:
        """Server mit und ohne Stammdaten; Client-Netze haben ihre eigene Seite."""
        found = {name.casefold(): name for _, name, _ in systems.names()}
        for server in repository.list_servers():
            if not server.is_client_net:
                found.setdefault(server.name.casefold(), server.name)
        return sorted(found.values(), key=str.casefold)

    @router.get("/rules/new", response_class=HTMLResponse)
    def rule_start(request: Request, session: SessionDep, name: str = "") -> Response:
        require_write(request)
        name = " ".join(name.split())[:253]
        problem, url = "", ""
        if name:
            # Ein Kurzname wie beim Anlegen mit den DNS-Suchsuffixen ergänzt, ohne das DNS.
            candidates = [name] if "." in name else [name, *(f"{name}.{s}" for s in suffixes)]
            hits = (repository.find_server_id_by_name(c) for c in candidates)
            server_id = next((hit for hit in hits if hit is not None), None)
            server = repository.get_server(server_id) if server_id is not None else None
            if server is not None:
                if server.is_client_net:
                    return ctx.redirect(f"/servers/{server.id}#rules")
                if server.ip_address:
                    return ctx.redirect(f"/servers/{server.id}/rules/edit")
                name, problem, url = server.name, MISSING_ADDRESS, form_url(f"{server.id}/edit")
            else:
                wanted = {candidate.casefold() for candidate in candidates}
                system = next((s for s in systems.names() if s[1].casefold() in wanted), None)
                if system is not None:
                    name, problem = system[1], MISSING_RECORD
                    url = form_url("new", system=system[0])
                else:
                    problem, url = UNKNOWN, form_url("new", name=name)
        if problem in (MISSING_ADDRESS, MISSING_RECORD) and may_write_in(request, owner_app):
            return RedirectResponse(url, status_code=303)
        return ctx.render(
            request,
            "rule_start.html",
            session,
            options=names(),
            server_name=name,
            problem=problem,
            server_url=url,
        )

    return router
