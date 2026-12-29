"""Regeln eines Servers: Editor, Tickets zu geänderten Regeln, einzelne Regel löschen."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, replace
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import FormData
from starlette.exceptions import HTTPException as StarletteHTTPException

from ... import followups
from ...devopstickets import TicketNotCreated, failed_query, personal_client, request_log
from ...fielderrors import FormError
from ...repository import Session
from ...systems.web.server_form_return import DNS_HINTS
from ...ui.kit import SessionDep, recorded, require_write
from ..models import PendingTicket, RuleEdit, RuleRecord, RuleRowError, SavedRule, ServerRecord
from ..tickets import RuleTicketService, ticket_payload, ticket_row
from ..validation import RuleInput
from .common import ViewerDep, _form_str, unlocked
from .context import WebContext, rule_gone
from .returnto import clean, target

logger = logging.getLogger(__name__)

_MAX_EDITOR_ROWS = 500
_NEW_ROWS_VISIBLE = 1
_NEW_ROWS_TOTAL = 20
_ROW_FIELD = re.compile(r"^rule-(\d{1,4})-(id|stamp|[a-z_]+)$")
# Felder je Zeile plus Kennung und Stand, dazu CSRF-Token und Schalter.
_MAX_EDITOR_FIELDS = _MAX_EDITOR_ROWS * (len(RuleInput.FIELDS) + 2) + 4

_PLAIN_SAVED = frozenset({"rules_saved", "rules_unchanged"})
"""Meldungen ohne Hinweis zum Ticket; nach ihnen geht es zurück zur Ausgangsseite."""


@dataclass(frozen=True)
class EditorRow:
    """Eine Regel auf der Seite "Regeln bearbeiten"."""

    index: int
    values: RuleInput
    rule_id: int | None = None
    stamp: str = ""
    error: ValueError | None = None
    """Fehler der Zeile; FormError zeigt die Seite am Feld."""
    hidden: bool = False

    @classmethod
    def of_rule(cls, index: int, rule: RuleRecord) -> EditorRow:
        return cls(index, rule.as_input(), rule.id, rule.stamp)

    @property
    def number(self) -> int:
        return self.index + 1

    @property
    def is_blank(self) -> bool:
        """Eine leere neue Zeile wird ignoriert; Rolle und Protokoll haben immer einen Wert."""
        v = self.values
        return self.rule_id is None and not any(
            value.strip()
            for value in (v.peer, v.ports, v.tenants, v.ticket_reference, v.form_url, v.description)
        )


def editor_rows(rows: list[EditorRow]) -> list[EditorRow]:
    """Ergänzt leere Zeilen für neue Regeln; die erste ist sichtbar, der Rest auf Knopfdruck."""
    filled = [row for row in rows if not row.is_blank]
    start = len(filled)
    extra = [
        EditorRow(start + i, RuleInput(), hidden=i >= _NEW_ROWS_VISIBLE)
        for i in range(_NEW_ROWS_TOTAL)
    ]
    return [replace(row, index=i) for i, row in enumerate(filled)] + extra


def _rows_from_form(form: FormData) -> list[EditorRow]:
    fields: dict[int, dict[str, str]] = {}
    for key, value in form.items():
        match = _ROW_FIELD.match(key)
        if match and isinstance(value, str):
            fields.setdefault(int(match.group(1)), {})[match.group(2)] = value
    rows = []
    for position, index in enumerate(sorted(fields)):
        raw = fields[index]
        rule_id = raw.get("id", "")
        rows.append(
            EditorRow(
                position,
                RuleInput.from_form(raw),
                int(rule_id)
                if rule_id.isascii() and rule_id.isdigit() and len(rule_id) < 10
                else None,
                raw.get("stamp", ""),
            )
        )
    return rows


def create_router(ctx: WebContext) -> APIRouter:
    router = APIRouter()
    load_rule = ctx.load_rule

    def load_server(server_id: int) -> ServerRecord:
        """Alle Routen hier ändern Regeln oder Tickets; nur die Weiterleitung liest."""
        return unlocked(ctx.load_server(server_id))

    read_form = ctx.read_form
    redirect = ctx.redirect
    render = ctx.render
    repository = ctx.repository

    def rules_edit_page(
        request: Request,
        session: Session,
        server: ServerRecord,
        rows: list[EditorRow],
        *,
        editor_ticket: bool,
        status_code: int = 200,
        pat_refused: bool = False,
        single: RuleRecord | None = None,
        back: str = "",
    ) -> Response:
        """``single``: nur diese eine Regel, danach zurück zu ``back``; sonst alle des Servers."""
        return render(
            request,
            "rules_edit.html",
            session,
            server=server,
            editor=rows,
            editor_ticket=editor_ticket,
            dns_hint=DNS_HINTS.get(request.query_params.get("dns", "")),
            pat_refused=pat_refused,
            editor_errors=any(row.error for row in rows),
            single=single,
            back=back,
            cancel_url=target(back, server, single.id if single else None),
            tickets_enabled=ctx.tickets is not None,
            tenant_options=ctx.suggestion_store.for_forms()["tenants"],
            status_code=status_code,
        )

    # --- Firewall-Regeln ------------------------------------------------------------------

    @router.get("/servers/{server_id}/rules")
    def rule_list_redirect(server_id: int, _: ViewerDep) -> Response:
        """Neu laden nach einem Formularfehler: zurück zur Serverseite statt 405."""
        return redirect(f"/servers/{ctx.load_server(server_id).id}#rules")

    @router.get("/servers/{server_id}/rules/edit", response_class=HTMLResponse)
    def rules_edit_form(request: Request, server_id: int, session: SessionDep) -> Response:
        server = load_server(server_id)
        if not server.is_client_net and not server.ip_address:
            # Ohne Adresse lässt sich keine Regel speichern; die Auswahl sagt, was fehlt.
            return redirect("/rules/new?" + urlencode({"name": server.name}))
        rules = repository.list_rules(server.id)
        rows = [EditorRow.of_rule(i, rule) for i, rule in enumerate(rules)]
        return rules_edit_page(request, session, server, editor_rows(rows), editor_ticket=True)

    @router.post("/servers/{server_id}/rules/edit", response_class=HTMLResponse)
    async def rules_edit(request: Request, server_id: int, session: SessionDep) -> Response:
        async with read_form(request, session.csrf_token, max_fields=_MAX_EDITOR_FIELDS) as form:
            rows = _rows_from_form(form)
            want_ticket = _form_str(form.get("create_ticket")) == "1"

        def handle() -> Response:
            return save(request, session, load_server(server_id), rows, want_ticket)

        return await run_in_threadpool(handle)

    @router.get("/servers/{server_id}/rules/{rule_id}/edit", response_class=HTMLResponse)
    def rule_edit_form(
        request: Request, server_id: int, rule_id: int, session: SessionDep, back: str = ""
    ) -> Response:
        require_write(request)
        server = load_server(server_id)
        rule = load_rule(server.id, rule_id)
        return rules_edit_page(
            request,
            session,
            server,
            [EditorRow.of_rule(0, rule)],
            editor_ticket=True,
            single=rule,
            back=clean(back),
        )

    @router.post("/servers/{server_id}/rules/{rule_id}/edit", response_class=HTMLResponse)
    async def rule_edit(
        request: Request, server_id: int, rule_id: int, session: SessionDep, back: str = ""
    ) -> Response:
        """Eine einzelne Regel, von jeder Seite aus, die sie zeigt."""
        async with read_form(request, session.csrf_token, max_fields=_MAX_EDITOR_FIELDS) as form:
            rows = [row for row in _rows_from_form(form) if row.rule_id == rule_id][:1]
            want_ticket = _form_str(form.get("create_ticket")) == "1"

        def handle() -> Response:
            server = load_server(server_id)
            rule = load_rule(server.id, rule_id)
            if not rows:
                raise StarletteHTTPException(status_code=400)
            return save(request, session, server, rows, want_ticket, rule, clean(back))

        return await run_in_threadpool(handle)

    def save(
        request: Request,
        session: Session,
        server: ServerRecord,
        rows: list[EditorRow],
        want_ticket: bool,
        single: RuleRecord | None = None,
        back: str = "",
    ) -> Response:
        """Prüft und speichert die Zeilen gemeinsam; bei einem Fehler erscheint die Seite wieder."""

        def again(
            rows_shown: list[EditorRow],
            *,
            status_code: int = 400,
            editor_ticket: bool = want_ticket,
            pat_refused: bool = False,
        ) -> Response:
            return rules_edit_page(
                request,
                session,
                server,
                rows_shown if single else editor_rows(rows_shown),
                editor_ticket=editor_ticket,
                status_code=status_code,
                pat_refused=pat_refused,
                single=single,
                back=back,
            )

        if want_ticket and ctx.tickets is not None and not ctx.has_pat(session.user.id):
            # Kein Ticket ohne eigenes Zugriffstoken: nichts gespeichert, die Eingaben bleiben.
            return again(rows, status_code=403, editor_ticket=False, pat_refused=True)
        edits: list[RuleEdit] = []
        positions: list[int] = []
        checked: list[EditorRow] = []
        failed = False
        for position, row in enumerate(rows):
            if row.is_blank:
                checked.append(row)
                continue
            try:
                address = server.address(
                    int(row.values.address)
                    if row.values.address.isascii() and row.values.address.isdigit()
                    else None
                )
                if address is None:
                    raise FormError.one("address", "Bitte eine Adresse des Servers wählen")
                valid = row.values.validated(address.ip_address, address.id)
            except ValueError as exc:
                checked.append(replace(row, error=exc))
                failed = True
                continue
            checked.append(row)
            edits.append(RuleEdit(valid, row.rule_id, row.stamp))
            positions.append(position)

        if failed:
            return again(checked)
        try:
            saved = repository.save_rules(server.id, edits, session.user)
        except RuleRowError as exc:
            position = positions[exc.index]
            problem: ValueError = (
                FormError.one(exc.field, str(exc)) if exc.field else ValueError(str(exc))
            )
            checked[position] = replace(checked[position], error=problem)
            return again(checked)
        logger.info(
            "%d Regel(n) an Server %s von %s gespeichert",
            len(saved),
            server.id,
            session.user.username,
        )
        ctx.note(request, session, "Firewall-Regeln speichern", f"{server.name}: {len(saved)}")
        message = finish(server, saved, want_ticket, request, session)
        if single is None or message not in _PLAIN_SAVED:
            # Mit einem Hinweis zum Ticket immer zum Server der Regel: Dort steht das offene Ticket.
            return redirect(f"/servers/{server.id}?msg={message}#rules")
        if message == "rules_saved":
            message = "rule_saved"
        return RedirectResponse(target(back, server, single.id, message), status_code=303)

    def finish(
        server: ServerRecord,
        saved: list[SavedRule],
        want_ticket: bool,
        request: Request,
        session: Session,
    ) -> str:
        """Legt nach dem Speichern das gemeinsame Ticket an; liefert die Meldung für die Seite,
        nach einem Fehlschlag samt Schlüssel des Grunds."""
        if not saved:
            return "rules_unchanged"
        if not want_ticket or ctx.tickets is None:
            return "rules_saved"
        pairs = [(item, ticket_row(item, server.own_label)) for item in saved]
        pairs = [(item, row) for item, row in pairs if row is not None]
        if not pairs:
            return "rules_saved_no_ports"
        payload = ticket_payload(
            server,
            [row for _, row in pairs],
            ctx.tickets.link(server.id),
            [item.after.server_ip for item, _ in pairs],
        )
        pending = repository.add_rule_ticket(
            server.id, payload, [item.after.id for item, _ in pairs], session.user.id
        )
        try:
            submit(ctx.tickets, pending, request, session, "Firewall-Ticket anlegen")
        except TicketNotCreated as exc:
            logger.error("Ticket für Server %s nicht angelegt: %s", server.id, exc)
            if exc.token_missing:
                return "rules_saved_pat_required"
            return f"rules_saved_ticket_failed&{failed_query(session.user.id, exc)}"
        return "rules_saved_ticket"

    def submit(
        tickets: RuleTicketService,
        pending: PendingTicket,
        request: Request,
        session: Session,
        action: str,
    ) -> None:
        """Der gemeinsame Ablauf (``devopstickets``): Zugang der Person, senden, Eintrag im
        Änderungsprotokoll mit Nummer oder Grund."""
        client = personal_client(lambda: ctx.ticket_client(session.user.id))
        tickets.submit(
            pending, client, request_log(request, ctx.audit, session.user.username, action)
        )

    @router.post("/servers/{server_id}/tickets/{ticket_id}/retry")
    async def ticket_retry(
        request: Request, server_id: int, ticket_id: int, session: SessionDep
    ) -> Response:
        if ctx.tickets is None:
            raise StarletteHTTPException(status_code=404)
        tickets = ctx.tickets
        async with read_form(request, session.csrf_token):
            pass

        def handle() -> Response:
            server = load_server(server_id)
            pending = repository.get_pending_ticket(server.id, ticket_id)
            if pending is None:
                raise StarletteHTTPException(status_code=404)
            try:
                submit(tickets, pending, request, session, "Firewall-Ticket erneut anlegen")
            except TicketNotCreated as exc:
                if exc.token_missing:
                    return redirect(f"/servers/{server.id}?msg=pat_required#rules")
                logger.error("Ticket für Server %s nicht angelegt: %s", server.id, exc)
                query = failed_query(session.user.id, exc)
                return redirect(f"/servers/{server.id}?msg=rules_ticket_failed&{query}#rules")
            return redirect(f"/servers/{server.id}?msg=rules_ticket_created#rules")

        return await run_in_threadpool(handle)

    @router.post("/servers/{server_id}/tickets/{ticket_id}/discard")
    async def ticket_discard(
        request: Request, server_id: int, ticket_id: int, session: SessionDep
    ) -> Response:
        async with read_form(request, session.csrf_token):
            pass

        def handle() -> Response:
            server = load_server(server_id)
            # Seit 3.71.0: der Eintrag in der Transaktion der Löschung. Sie schreibt ihn
            # auch, wenn sie nichts trifft; deshalb vorher prüfen (bisher: 404 ohne Eintrag).
            if repository.get_pending_ticket(server.id, ticket_id) is None:
                raise StarletteHTTPException(status_code=404)
            with recorded(ctx.note, request, session, "Firewall-Ticket verwerfen", server.name):
                repository.discard_rule_ticket(server.id, ticket_id)
            logger.info(
                "Offenes Ticket an Server %s von %s verworfen", server.id, session.user.username
            )
            return redirect(f"/servers/{server.id}?msg=rules_ticket_discarded#rules")

        return await run_in_threadpool(handle)

    def with_rules(server_id: int) -> tuple[ServerRecord, list[RuleRecord]]:
        """Server mit seinen Regeln; 404 für ein Client-Netz (dort löscht man das Netz) und,
        wenn es nichts zu löschen gibt."""
        server = load_server(server_id)
        rules = [] if server.is_client_net else repository.list_rules(server.id)
        if not rules:
            raise StarletteHTTPException(status_code=404)
        return server, rules

    @router.get("/servers/{server_id}/rules/delete", response_class=HTMLResponse)
    def rules_delete_confirm(request: Request, server_id: int, session: SessionDep) -> Response:
        require_write(request)
        server, rules = with_rules(server_id)
        return render(
            request,
            "confirm_delete.html",
            session,
            server=server,
            all_rules=rules,
            followup=followups.preview(
                ctx.followups, request, [rule_gone(server, rule) for rule in rules]
            ),
        )

    @router.post("/servers/{server_id}/rules/delete")
    async def rules_delete(request: Request, server_id: int, session: SessionDep) -> Response:
        """„Alle Regeln löschen“: Die Stammdaten des Servers bleiben."""
        async with read_form(request, session.csrf_token):
            pass

        def handle() -> Response:
            server, rules = with_rules(server_id)
            target = f"{server.name}: alle {len(rules)} Regel(n)"
            with recorded(ctx.note, request, session, "Firewall-Regeln löschen", target):
                repository.delete_rules(server.id)
            logger.info(
                "Alle Regeln an Server %s von %s gelöscht", server.id, session.user.username
            )
            response = redirect(f"/servers/{server.id}?msg=all_rules_deleted#rules")
            response.background = followups.after_delete(
                ctx.followups, request, [rule_gone(server, rule) for rule in rules]
            )
            return response

        return await run_in_threadpool(handle)

    @router.get("/servers/{server_id}/rules/{rule_id}/delete", response_class=HTMLResponse)
    def rule_delete_confirm(
        request: Request, server_id: int, rule_id: int, session: SessionDep, back: str = ""
    ) -> Response:
        require_write(request)
        server = load_server(server_id)
        rule = load_rule(server.id, rule_id)
        return render(
            request,
            "confirm_delete.html",
            session,
            server=server,
            rule=rule,
            back=clean(back),
            cancel_url=target(clean(back), server, rule.id),
            followup=followups.preview(ctx.followups, request, [rule_gone(server, rule)]),
        )

    @router.post("/servers/{server_id}/rules/{rule_id}/delete")
    async def rule_delete(
        request: Request, server_id: int, rule_id: int, session: SessionDep, back: str = ""
    ) -> Response:
        async with read_form(request, session.csrf_token):
            pass

        def handle() -> Response:
            server = load_server(server_id)
            rule = load_rule(server.id, rule_id)
            # Seit 3.71.0: der Eintrag in der Transaktion der Löschung.
            with recorded(
                ctx.note,
                request,
                session,
                "Firewall-Regel löschen",
                f"{server.name}: Regel {rule.id}",
            ):
                repository.delete_rule(server.id, rule.id)
            logger.info(
                "Regel %s an Server %s von %s gelöscht", rule.id, server.id, session.user.username
            )
            response = RedirectResponse(
                target(clean(back), server, msg="rule_deleted"), status_code=303
            )
            response.background = followups.after_delete(
                ctx.followups, request, [rule_gone(server, rule)]
            )
            return response

        return await run_in_threadpool(handle)

    return router
