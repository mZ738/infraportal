"""Server / Systeme: Verbindungen von Hand eintragen, bearbeiten und löschen.

Schreiben darf die Rolle „Benutzer“. Client-Netze stehen nur zur Wahl, wenn man das
Firewall-Management sieht. Wer auf Teams eingeschränkt ist, wählt aus seinen Servern; einen
Eintrag, der den Server eines anderen Teams berührt, kann er nicht ändern (``teamscope``).
"""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from ... import edits
from ...config import FIREWALL_APP
from ...fielderrors import Collector, FormError
from ...hostnames import short_name
from ...repository import Session
from ...ui.kit import SessionDep, posted, recorded, require_write, sees
from ..connection_store import (
    MAX_PEER_NAME,
    PROTOCOLS,
    ConnectionEntry,
    ConnectionInput,
    ConnectionStore,
    End,
    between,
    parse_details,
)
from .common import PREFIX
from .context import SystemsContext

FIELDS = ("source", "target", "foreign", "protocol", "ports", "purpose")
TITLES = {
    "source": "Von",
    "target": "Nach",
    "foreign": edits.Field("Ein Ende ist ein Fremdsystem", {"1": "ja", "": "nein"}),
    "purpose": "Zweck",
    "protocol": edits.Field("Protokoll", PROTOCOLS),
    "ports": "Ports",
}
"""Die Felder in der Meldung zu gleichzeitigem Bearbeiten (``edits.guard``)."""


@dataclass(frozen=True)
class _Names:
    """Was in „Von“ und „Nach“ zur Wahl steht: Kennung → Name."""

    systems: dict[int, str]
    nets: dict[int, str]

    @property
    def choices(self) -> list[str]:
        return sorted({*self.systems.values(), *self.nets.values()}, key=str.casefold)

    def find(self, raw: str, foreign: bool) -> End:
        name = " ".join(raw.split())
        if not name:
            raise ValueError("Bitte einen Server, ein Client-Netz oder ein Fremdsystem angeben")
        for number, known in self.systems.items():
            if known.casefold() == name.casefold():
                return End(known, system_id=number)
        for number, known in self.nets.items():
            if known.casefold() == name.casefold():
                return End(known, net_id=number)
        # Ein Kurzname genügt, wenn er eindeutig ist; ein bloßer Teil des Namens nicht.
        wanted = name.casefold()
        short = [key for key, known in self.systems.items() if short_name(known) == wanted]
        if len(short) == 1:
            return End(self.systems[short[0]], system_id=short[0])
        shown = name[:80]
        if short:
            raise ValueError(f"„{shown}“ ist mehrdeutig. Bitte den vollständigen Namen angeben.")
        if not foreign:
            raise ValueError(
                f"„{shown}“ steht nicht zur Auswahl. Für ein System, das nicht im Portal steht,"
                " „Fremdsystem“ ankreuzen."
            )
        if len(name) > MAX_PEER_NAME:
            raise ValueError(f"Höchstens {MAX_PEER_NAME} Zeichen")
        return End(name)


def create_router(ctx: SystemsContext, store: ConnectionStore) -> APIRouter:
    router = APIRouter()
    note = ctx.note

    def names(request: Request, entry: ConnectionEntry | None = None) -> _Names:
        nets = {
            item.id: item.name
            for item in ctx.akte.connections.read(False)[0]
            if item.client_net
            and (sees(request, FIREWALL_APP) or (entry and entry.peer_net_id == item.id))
        }
        systems = {item.id: item.name for item in ctx.repository.list_systems()}
        return _Names(systems, nets)

    def ends(entry: ConnectionInput, known: _Names) -> tuple[str, str]:
        """(Von, Nach) als Text."""
        own = known.systems.get(entry.system_id, "")
        if entry.peer_system_id is not None:
            peer = known.systems.get(entry.peer_system_id, "")
        elif entry.peer_net_id is not None:
            peer = known.nets.get(entry.peer_net_id, "")
        else:
            peer = entry.peer_name
        return (peer, own) if entry.inbound else (own, peer)

    def target(entry: ConnectionInput, known: _Names) -> str:
        """Für das Änderungsprotokoll: „a → b: Zweck (TCP 443)“."""
        source, destination = ends(entry, known)
        service = f"{entry.protocol.upper()} {entry.ports}".strip()
        return f"{source} → {destination}: {entry.purpose}" + (f" ({service})" if service else "")

    def checked(fields: dict[str, str], known: _Names) -> ConnectionInput:
        errors = Collector()
        foreign = fields["foreign"] == "1"
        source = destination = None
        with errors.field("source"):
            source = known.find(fields["source"][:400], foreign)
        with errors.field("target"):
            destination = known.find(fields["target"][:400], foreign)
        stored = None
        if source is not None and destination is not None:
            with errors.field("target"):
                stored = between(source, destination)
        details = None
        with errors.field("purpose"):
            details = parse_details(
                fields["protocol"], fields["ports"][:400], fields["purpose"][:1000]
            )
        errors.raise_if_any()
        if stored is None or details is None:  # ohne Fehler oben sind beide gesetzt
            raise StarletteHTTPException(status_code=400)
        return ConnectionInput(*stored, *details)

    def origin(request: Request) -> int | None:
        """Server, von dessen Seite das Formular kam; dorthin führt es zurück."""
        raw = request.query_params.get("system", "")
        number = int(raw) if raw.isascii() and raw.isdigit() and len(raw) < 10 else 0
        return number if number and ctx.repository.get_system(number) is not None else None

    def form(
        request: Request,
        session: Session,
        values: dict[str, str],
        known: _Names,
        entry: ConnectionEntry | None = None,
        error: FormError | None = None,
    ) -> Response:
        system = origin(request)
        return ctx.render(
            request,
            "connection_form.html",
            session,
            values=values,
            entry=entry,
            label=target(entry, known) if entry else "",
            choices=known.choices,
            protocols=PROTOCOLS,
            origin=system,
            back=_page(system),
            error=error,
            status_code=error.status_code if error else 200,
        )

    def _page(system: int | None, message: str = "") -> str:
        query = f"?msg={message}" if message else ""
        if system is None:
            return f"{PREFIX}/connections{query}"
        return f"{PREFIX}/systems/{system}{query}#verbindungen"

    def back(request: Request, message: str) -> Response:
        return RedirectResponse(_page(origin(request), message), status_code=303)

    def own_entry(entry_id: int) -> ConnectionEntry:
        entry = store.get(entry_id)
        if entry is None:
            raise StarletteHTTPException(status_code=404)
        return entry

    def form_values(request: Request, entry_id: int) -> dict[str, str]:
        """Der gespeicherte Eintrag, wie das Formular ihn zeigt."""
        entry = own_entry(entry_id)
        source, destination = ends(entry, names(request, entry))
        return {
            "source": source,
            "target": destination,
            "foreign": "1" if entry.peer_name else "",
            "protocol": entry.protocol,
            "ports": entry.ports,
            "purpose": entry.purpose,
        }

    @router.get("/connections/new", response_class=HTMLResponse)
    def connection_new(request: Request, session: SessionDep) -> Response:
        require_write(request)
        known = names(request)
        system = origin(request)
        start = known.systems.get(system, "") if system is not None else ""
        return form(request, session, {"source": start}, known)

    @router.post("/connections/new", response_class=HTMLResponse)
    async def connection_add(request: Request, session: SessionDep) -> Response:
        require_write(request)
        fields = await posted(request, session, *FIELDS)

        def handle() -> Response:
            known = names(request)
            try:
                entry = checked(fields, known)
                with recorded(note, request, session, "Verbindung eintragen", target(entry, known)):
                    store.add(entry, session.user.username)
            except FormError as exc:
                return form(request, session, fields, known, error=exc)
            return back(request, "connection_added")

        return await run_in_threadpool(handle)

    @router.get("/connections/{entry_id}/edit", response_class=HTMLResponse)
    def connection_edit(request: Request, entry_id: int, session: SessionDep) -> Response:
        require_write(request)
        entry = own_entry(entry_id)
        values = edits.marked(form_values(request, entry_id))
        return form(request, session, values, names(request, entry), entry)

    @router.post("/connections/{entry_id}/edit", response_class=HTMLResponse)
    async def connection_save(request: Request, entry_id: int, session: SessionDep) -> Response:
        require_write(request)
        fields = await posted(request, session, *FIELDS, edits.SEEN)

        def handle() -> Response:
            before = own_entry(entry_id)
            known = names(request, before)
            old = target(before, known)
            try:
                entry = checked(fields, known)
                new = target(entry, known)
                text = new if old == new else f"{old} → jetzt {new}"
                action = "Eingetragene Verbindung bearbeiten"
                with (
                    edits.guard(
                        ctx.repository.database,
                        f"systems/connections/{entry_id}",
                        lambda: form_values(request, entry_id),
                        fields,
                        TITLES,
                        session,
                    ),
                    recorded(note, request, session, action, text),
                ):
                    store.update(before.id, entry)
            except edits.EditConflictError as exc:
                current = own_entry(entry_id)
                return form(request, session, exc.values, names(request, current), current, exc)
            except FormError as exc:
                return form(request, session, fields, known, before, exc)
            return back(request, "connection_saved")

        return await run_in_threadpool(handle)

    @router.post("/connections/{entry_id}/delete")
    async def connection_delete(request: Request, entry_id: int, session: SessionDep) -> Response:
        require_write(request)
        confirmed = (await posted(request, session, "confirm"))["confirm"] == "1"

        def handle() -> Response:
            entry = own_entry(entry_id)
            if not confirmed:
                raise StarletteHTTPException(status_code=400)
            text = target(entry, names(request, entry))
            with recorded(note, request, session, "Eingetragene Verbindung löschen", text):
                store.delete(entry.id)
            return back(request, "connection_deleted")

        return await run_in_threadpool(handle)

    return router
