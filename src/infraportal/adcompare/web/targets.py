"""AD-Vergleich: Sollvorlagen pflegen, einen Benutzer abgleichen, fehlende Gruppen beantragen.

Seit 3.69.0 (``targets.py``). Pflegen und Beantragen braucht die Rolle „Benutzer“ in dieser
Anwendung; Ansehen reicht „Nur-Lesen“. Das Ticket entsteht nur mit eingerichtetem Projekt
(Verwaltung → AD-Vergleich, Abschnitt „Tickets für fehlende AD-Gruppen“).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Sequence
from contextlib import nullcontext
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from ... import edits
from ...audit import note as audit_note
from ...db import utc_now
from ...devopstickets import (
    FAILED,
    TicketNotCreated,
    failed_query,
    personal_client,
    request_log,
    send,
)
from ...repository import Session
from ...ui.kit import SessionDep, posted, recorded, require_write
from ..targets import (
    MAX_COMBINED,
    Target,
    TargetCheck,
    TargetError,
    TargetStore,
    build_draft,
    check,
    combine,
    parse_groups,
    requested,
)
from .common import PREFIX
from .context import AdcompareContext

logger = logging.getLogger("infraportal.adcompare")

FLASH = {
    "target_saved": ("success", "Die Sollvorlage wurde gespeichert."),
    "target_deleted": ("success", "Die Sollvorlage wurde gelöscht."),
    "requested": ("success", "Das Ticket für die fehlenden Gruppen wurde angelegt."),
    "nothing_missing": ("info", "Laut Vorlage fehlt keine Gruppe; es wurde kein Ticket angelegt."),
    "ticket_failed": ("error", "Das Ticket ließ sich nicht anlegen."),
    "pat_required": (
        "error",
        "Kein Ticket angelegt: Dafür brauchst du ein eigenes Zugriffstoken für Azure DevOps.",
    ),
}

EDIT_TITLES = {"name": "Name", "description": "Beschreibung", "groups": "Gruppen"}
"""Die Felder in der Meldung zu gleichzeitigem Bearbeiten (``edits.guard``)."""

TICKET_FAILED = frozenset({"ticket_failed"})
"""Meldungen, an die die Seite den Grund aus Azure DevOps hängt (``devopstickets.explain``)."""


@dataclass(frozen=True)
class TargetView:
    """Was die Seite „Benutzer“ zum Abgleich zeigt."""

    targets: list[Target]
    chosen: tuple[int, ...] = ()
    """Nummern der gewählten Vorlagen; ihre Gruppen zählen zusammen."""
    result: TargetCheck | None = None
    already: frozenset[str] = frozenset()
    requests: tuple = ()


def picked(targets: Iterable[Target], raw: Sequence[str]) -> list[Target]:
    """Die gewählten Vorlagen (``vorlage`` mehrfach) in der Reihenfolge der Liste, höchstens
    :data:`MAX_COMBINED`; was es nicht gibt, fällt weg."""
    wanted = {int(v) for v in raw if v.isascii() and v.isdigit() and len(v) < 10}
    return [target for target in targets if target.id in wanted][:MAX_COMBINED]


def create_view(store: TargetStore) -> Callable[[Sequence[str], Any], TargetView]:
    """Der Abgleich für die Seite „Benutzer“; dort gebraucht, deshalb ohne Router."""

    def view(raw: Sequence[str], side: Any) -> TargetView:
        """Abgleich des einen gefundenen Benutzers mit den gewählten Vorlagen."""
        targets = store.all()
        chosen = picked(targets, raw)
        numbers = tuple(target.id for target in chosen)
        if not chosen or side is None or side.found is None:
            return TargetView(targets, numbers)
        found = side.found
        history = tuple(store.requests_for(found.user.sam, found.domain))
        return TargetView(
            targets,
            numbers,
            check(combine(chosen), found),
            frozenset(requested(history)),
            history,
        )

    return view


def create_router(ctx: AdcompareContext) -> APIRouter:
    prefix, store, render, read_user = PREFIX, ctx.store, ctx.render, ctx.read
    settings = ctx.settings.adcompare_tickets
    client = ctx.work_items if ctx.settings.azure_devops is not None else None
    base_url, audit = ctx.settings.base_url or "", ctx.audit
    zone = ctx.settings.display_timezone
    database = ctx.database
    if store is None or database is None:
        raise ValueError("Sollvorlagen brauchen die Datenbank.")
    router = APIRouter()
    tickets = client is not None and bool(settings.project)

    def note(request: Request, session: Session, action: str, target: str, ok: bool = True) -> None:
        audit_note(
            request,
            audit,
            session.user.username,
            action,
            target=target,
            outcome="ok" if ok else FAILED,
        )

    def target_page(request: Request, session: Session, **context: Any) -> Response:
        return render(
            request,
            session,
            "targets.html",
            targets=store.all(),
            tickets_enabled=tickets,
            values=context.pop("values", {}),
            **context,
        )

    @router.get("/vorlagen", response_class=HTMLResponse)
    def target_list(request: Request, session: SessionDep) -> Response:
        return target_page(request, session)

    @router.get("/vorlagen/{target_id}", response_class=HTMLResponse)
    def target_edit(request: Request, target_id: int, session: SessionDep) -> Response:
        values = edits.marked(stored_values(target_id))
        return target_page(request, session, editing=load(target_id), values=values)

    def load(target_id: int) -> Target:
        target = store.get(target_id)
        if target is None:
            raise StarletteHTTPException(status_code=404)
        return target

    def stored_values(target_id: int) -> dict[str, str]:
        target = load(target_id)
        return {
            "name": target.name,
            "description": target.description,
            "groups": "\n".join(target.groups),
        }

    async def save(request: Request, session: Session, target_id: int | None) -> Response:
        require_write(request)
        fields = await posted(request, session, *EDIT_TITLES, edits.SEEN)

        def handle() -> Response:
            editing = None if target_id is None else load(target_id)
            guarded = (
                nullcontext()
                if editing is None
                else edits.guard(
                    database,
                    f"adcompare/target/{editing.id}",
                    lambda: stored_values(editing.id),
                    fields,
                    EDIT_TITLES,
                    session,
                )
            )
            try:
                groups = parse_groups(fields["groups"])
                with guarded:
                    number = store.save(
                        target_id, fields["name"], fields["description"], groups, now=utc_now()
                    )
            except TargetError as exc:
                return target_page(
                    request,
                    session,
                    editing=editing,
                    values=fields,
                    error=str(exc),
                    status_code=400,
                )
            except edits.EditConflictError as exc:
                return target_page(
                    request,
                    session,
                    editing=editing,
                    values=exc.values,
                    error=exc,
                    status_code=exc.status_code,
                )
            action = "AD-Sollvorlage anlegen" if target_id is None else "AD-Sollvorlage ändern"
            note(request, session, action, f"{' '.join(fields['name'].split())} ({len(groups)})")
            return RedirectResponse(
                f"{prefix}/vorlagen?msg=target_saved#vorlage-{number}", status_code=303
            )

        return await run_in_threadpool(handle)

    @router.post("/vorlagen/new", response_class=HTMLResponse)
    async def target_new(request: Request, session: SessionDep) -> Response:
        return await save(request, session, None)

    @router.post("/vorlagen/{target_id}", response_class=HTMLResponse)
    async def target_save(request: Request, target_id: int, session: SessionDep) -> Response:
        return await save(request, session, target_id)

    @router.post("/vorlagen/{target_id}/delete")
    async def target_delete(request: Request, target_id: int, session: SessionDep) -> Response:
        require_write(request)
        await posted(request, session)

        def handle() -> Response:
            target = store.get(target_id)
            if target is None:
                raise StarletteHTTPException(status_code=404)
            # Seit 3.71.0: der Eintrag in der Transaktion der Löschung.
            with recorded(note, request, session, "AD-Sollvorlage löschen", target.name):
                store.delete(target_id)
            return RedirectResponse(f"{prefix}/vorlagen?msg=target_deleted", status_code=303)

        return await run_in_threadpool(handle)

    @router.post("/vorlagen/{target_id}/beantragen")
    async def target_request(request: Request, target_id: int, session: SessionDep) -> Response:
        """Ein Ticket mit allen fehlenden Gruppen; das AD wird dafür frisch gelesen. Weitere
        gewählte Vorlagen stehen mit Komma in ``weitere``."""
        require_write(request)
        fields = await posted(request, session, "a", "da", "weitere")
        if not tickets or client is None:
            raise StarletteHTTPException(status_code=404)
        if await run_in_threadpool(store.get, target_id) is None:
            raise StarletteHTTPException(status_code=404)
        wanted = [str(target_id), *fields["weitere"].split(",")]
        chosen = picked(await run_in_threadpool(store.all), wanted)
        target = combine(chosen)
        numbers = [str(item.id) for item in chosen]
        # Kein Ticket ohne eigenes Zugriffstoken: abgelehnt, bevor AD und Azure DevOps gefragt
        # werden.
        if not await run_in_threadpool(ctx.has_pat, session.user.id):
            query = {"a": fields["a"], "da": fields["da"], "vorlage": numbers}
            return RedirectResponse(
                f"{prefix}/?{urlencode({**query, 'msg': 'pat_required'}, doseq=True)}",
                status_code=303,
            )
        side = await run_in_threadpool(read_user, fields["a"], fields["da"])
        if side.found is None:
            raise StarletteHTTPException(status_code=404)
        found = side.found
        back = {"a": found.user.sam, "da": found.domain, "vorlage": numbers}
        result = check(target, found)
        if not result.missing:
            return RedirectResponse(
                f"{prefix}/?{urlencode({**back, 'msg': 'nothing_missing'}, doseq=True)}",
                status_code=303,
            )
        label = f"{found.user.sam}@{found.domain}: {target.name}"
        link = f"{base_url}{prefix}/?{urlencode(back, doseq=True)}" if base_url else ""
        actor, shared = session.user.username, client

        def create() -> int:
            """Der gemeinsame Ablauf (``devopstickets``): Zugang der Person, senden, Eintrag im
            Änderungsprotokoll mit Nummer oder Grund."""
            own = personal_client(lambda: ctx.ticket_client(session.user.id))

            def call() -> int:
                draft = build_draft(
                    settings, result, found, actor=actor, link=link, now=utc_now(), zone=zone
                )
                return (own or shared).create(draft)

            return send(
                request_log(request, audit, actor, "AD-Gruppen beantragen"),
                label,
                call,
                created=f"{label} ({len(result.missing)})",
            )

        try:
            number = await run_in_threadpool(create)
        except TicketNotCreated as exc:
            logger.warning("Ticket für fehlende AD-Gruppen gescheitert (%s): %s", label, exc)
            failed = (
                "msg=pat_required"
                if exc.token_missing
                else f"msg=ticket_failed&{failed_query(session.user.id, exc)}"
            )
            return RedirectResponse(
                f"{prefix}/?{urlencode(back, doseq=True)}&{failed}", status_code=303
            )
        await run_in_threadpool(store.record, result, found, number, actor, utc_now())
        return RedirectResponse(
            f"{prefix}/?{urlencode({**back, 'msg': 'requested'}, doseq=True)}", status_code=303
        )

    return router
