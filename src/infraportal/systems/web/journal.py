"""Server / Systeme: Änderungen von Hand in den Verlauf eintragen, bearbeiten und löschen."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from ... import edits
from ...db import utc_now
from ...fielderrors import FormError
from ...repository import Session
from ...ui.kit import SessionDep, posted, recorded, require_write
from ..journal import JournalEntry, JournalInput, JournalStore, parse_journal
from ..models import SystemRecord
from .common import PREFIX
from .context import SystemsContext

FIELDS = ("at", "text", "details", "ticket_reference")
TITLES = {
    "at": "Zeitpunkt",
    "text": "Änderung",
    "details": "Einzelheiten",
    "ticket_reference": "Ticket-Nr.",
}
"""Die Felder in der Meldung zu gleichzeitigem Bearbeiten (``edits.guard``)."""


def create_router(ctx: SystemsContext, store: JournalStore) -> APIRouter:
    router = APIRouter()
    load = ctx.load
    note = ctx.note
    zone = ctx.settings.display_timezone

    def target(system: SystemRecord, entry: JournalInput) -> str:
        """Für das Änderungsprotokoll: Server, Zeitpunkt, Text und Ticket."""
        ticket = f" (Ticket {entry.ticket_reference})" if entry.ticket_reference else ""
        return f"{system.name}: {ctx.local_datetime(entry.changed_at)} {entry.text}{ticket}"

    def checked(fields: dict[str, str], before: JournalEntry | None = None) -> JournalInput:
        return parse_journal(
            fields["at"],
            fields["text"],
            fields["details"],
            fields["ticket_reference"],
            zone=zone,
            now=utc_now(),
            before=before,
        )

    def own_entry(system: SystemRecord, entry_id: int, session: Session) -> JournalEntry:
        """Der Eintrag dieses Servers, wenn der Benutzer ihn ändern darf; sonst 404 oder 403."""
        entry = store.get(system.id, entry_id)
        if entry is None:
            raise StarletteHTTPException(status_code=404)
        if not entry.may_change(session.user):
            raise StarletteHTTPException(status_code=403)
        return entry

    def form(
        request: Request,
        session: Session,
        system: SystemRecord,
        values: dict[str, str],
        entry: JournalEntry | None = None,
        error: FormError | None = None,
    ) -> Response:
        return ctx.render(
            request,
            "journal.html",
            session,
            system=system,
            entry=entry,
            values=values,
            error=error,
            status_code=error.status_code if error else 200,
        )

    def form_values(entry: JournalEntry) -> dict[str, str]:
        """Der gespeicherte Eintrag, wie das Formular ihn zeigt."""
        return {
            "at": ctx.local_datetime(entry.changed_at),
            "text": entry.text,
            "details": entry.details,
            "ticket_reference": entry.ticket_reference,
        }

    def back(system: SystemRecord, message: str) -> Response:
        return RedirectResponse(
            f"{PREFIX}/systems/{system.id}?msg={message}#changes", status_code=303
        )

    @router.get("/systems/{system_id}/journal/new", response_class=HTMLResponse)
    def journal_new(request: Request, system_id: int, session: SessionDep) -> Response:
        require_write(request)
        return form(request, session, load(system_id), {"at": ctx.local_datetime(utc_now())})

    @router.post("/systems/{system_id}/journal/new", response_class=HTMLResponse)
    async def journal_add(request: Request, system_id: int, session: SessionDep) -> Response:
        require_write(request)
        fields = await posted(request, session, *FIELDS)

        def handle() -> Response:
            system = load(system_id)
            try:
                entry = checked(fields)
            except FormError as exc:
                return form(request, session, system, fields, error=exc)
            with recorded(note, request, session, "Änderung eintragen", target(system, entry)):
                store.add(system.id, entry, session.user)
            return back(system, "journal_added")

        return await run_in_threadpool(handle)

    @router.get("/systems/{system_id}/journal/{entry_id}/edit", response_class=HTMLResponse)
    def journal_edit(
        request: Request, system_id: int, entry_id: int, session: SessionDep
    ) -> Response:
        require_write(request)
        system = load(system_id)
        entry = own_entry(system, entry_id, session)
        return form(request, session, system, edits.marked(form_values(entry)), entry)

    @router.post("/systems/{system_id}/journal/{entry_id}/edit", response_class=HTMLResponse)
    async def journal_save(
        request: Request, system_id: int, entry_id: int, session: SessionDep
    ) -> Response:
        require_write(request)
        fields = await posted(request, session, *FIELDS, edits.SEEN)

        def handle() -> Response:
            system = load(system_id)
            before = own_entry(system, entry_id, session)
            try:
                entry = checked(fields, before)
            except FormError as exc:
                return form(request, session, system, fields, before, exc)
            old, new = target(system, before), target(system, entry)
            text = new if old == new else f"{old} → {new.removeprefix(f'{system.name}: ')}"
            if entry.details != before.details:
                text += ", Einzelheiten geändert"
            try:
                with (
                    edits.guard(
                        ctx.repository.database,
                        f"systems/journal/{entry_id}",
                        lambda: form_values(own_entry(system, entry_id, session)),
                        fields,
                        TITLES,
                        session,
                    ),
                    recorded(note, request, session, "Eingetragene Änderung bearbeiten", text),
                ):
                    store.update(before.id, entry)
            except edits.EditConflictError as exc:
                current = own_entry(system, entry_id, session)
                return form(request, session, system, exc.values, current, exc)
            return back(system, "journal_saved")

        return await run_in_threadpool(handle)

    @router.post("/systems/{system_id}/journal/{entry_id}/delete")
    async def journal_delete(
        request: Request, system_id: int, entry_id: int, session: SessionDep
    ) -> Response:
        require_write(request)
        confirmed = (await posted(request, session, "confirm"))["confirm"] == "1"

        def handle() -> Response:
            system = load(system_id)
            entry = own_entry(system, entry_id, session)
            if not confirmed:
                raise StarletteHTTPException(status_code=400)
            text = target(system, entry)
            with recorded(note, request, session, "Eingetragene Änderung löschen", text):
                store.delete(entry.id)
            return back(system, "journal_deleted")

        return await run_in_threadpool(handle)

    return router
