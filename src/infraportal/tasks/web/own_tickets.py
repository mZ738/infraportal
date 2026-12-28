"""Aufgaben: die eigenen Tickets aus Azure DevOps auf „Meine Aufgaben“.

Oben auf der Seite wählt jeder, was sie zeigt: Aufgaben, Tickets oder beides (``options.py``). Die
Wahl ist eine eigene Einstellung des angemeldeten Benutzers,
deshalb auch für die Rolle „Nur-Lesen“ (``web/common.py``, ``_TASK_READER_POSTS``). Die Tickets
selbst liest ``lists.mine`` über ``ctx.own_tickets``; hier ändert sich nichts in Azure DevOps.

Dieses Modul ordnet die gelesenen Tickets für die Anzeige. Die Reihenfolge bringt der Leser mit
(Fälligkeit, Priorität, letzte Änderung); hier kommt der heutige Tag dazu, an dem „überfällig“
und „liegengeblieben“ hängen (``due.own_rows``, dieselbe Rechnung wie in der Tagesübersicht).

- Liste, nur Tickets: Gruppen nach Fälligkeit wie bei den Aufgaben (``due.py``).
- Liste, beides: dieselben Gruppen, darin Aufgaben und Tickets gemischt (``mixed_groups``).
- Kanban, nur Tickets: je Status in Azure DevOps eine Spalte (``OwnView.lanes``).
- Kanban, beides: die Tickets in den Spalten der Aufgaben (``ticket_columns``).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from ...config import TICKET_LANE_DEFAULT, TICKET_LANES
from ...tasklinks import OwnTickets
from ...ui.kit import SessionDep, posted
from ..due import DUE_GROUPS, OwnRow, due_key, own_rows
from ..models import STATUS_TITLES, Task
from ..options import CONTENTS, with_tickets
from .common import PREFIX, back_target
from .context import TasksContext


@dataclass(frozen=True)
class OwnGroup:
    key: str
    title: str
    rows: list[OwnRow]


@dataclass(frozen=True)
class OwnView:
    rows: list[OwnRow]
    """Alle gezeigten Tickets in der Reihenfolge des Lesers."""
    groups: list[OwnGroup]
    """Nach Fälligkeit, nur Gruppen mit Tickets."""
    lanes: list[OwnGroup]
    """Je Status eine Spalte, in der Reihenfolge, in der die Status in den Tickets zuerst
    vorkommen; ``key`` ist die laufende Nummer."""


def own_view(own: OwnTickets | None, today: date) -> OwnView:
    rows = own_rows(own, today)
    groups = [
        OwnGroup(key, title, [row for row in rows if row.due_key == key])
        for key, title in DUE_GROUPS
    ]
    by_state: dict[str, list[OwnRow]] = {}
    for row in rows:
        by_state.setdefault(row.ticket.state, []).append(row)
    return OwnView(
        rows=rows,
        groups=[group for group in groups if group.rows],
        lanes=[
            OwnGroup(str(index), state or "Ohne Status", found)
            for index, (state, found) in enumerate(by_state.items(), 1)
        ],
    )


@dataclass(frozen=True)
class Entry:
    """Eine Zeile der gemischten Liste: eine Aufgabe oder ein Ticket."""

    task: Task | None = None
    row: OwnRow | None = None


@dataclass(frozen=True)
class MixedGroup:
    key: str
    title: str
    entries: list[Entry]


def mixed_groups(tasks: Sequence[Task], rows: Sequence[OwnRow], today: date) -> list[MixedGroup]:
    """Aufgaben und Tickets in den Gruppen nach Fälligkeit, nur Gruppen mit Zeilen. In der
    Gruppe nach Datum; am selben Tag die Aufgaben vor den Tickets, jede Art in ihrer eigenen
    Reihenfolge (Aufgaben wie in der Aufgabenliste, Tickets wie vom Leser sortiert)."""
    found: list[tuple[date | None, int, int, Entry]] = [
        (task.due_on, 0, index, Entry(task=task)) for index, task in enumerate(tasks)
    ]
    found += [(row.ticket.due, 1, index, Entry(row=row)) for index, row in enumerate(rows)]
    found.sort(key=lambda item: (item[0] is None, item[0] or date.max, item[1], item[2]))
    buckets: dict[str, list[Entry]] = {key: [] for key, _ in DUE_GROUPS}
    for due, _, _, entry in found:
        buckets[due_key(due, today)].append(entry)
    return [MixedGroup(key, title, buckets[key]) for key, title in DUE_GROUPS if buckets[key]]


def ticket_lane(state: str, states: Sequence[tuple[str, str]]) -> str:
    """Spalte der Aufgaben für ein offenes Ticket mit diesem Status (``TASKS_TICKET_STATES``):
    was dort nicht steht, kommt nach „In Arbeit“; nie in eine Spalte außerhalb von
    ``TICKET_LANES``, also nie nach „Erledigt“."""
    wanted = " ".join(state.split()).casefold()
    for name, lane in states:
        if name.casefold() == wanted and lane in TICKET_LANES:
            return lane
    return TICKET_LANE_DEFAULT


def ticket_columns(
    rows: Sequence[OwnRow], states: Sequence[tuple[str, str]]
) -> dict[str, list[OwnRow]]:
    """Die Tickets je Spalte des Aufgaben-Boards, in der Reihenfolge des Lesers."""
    columns: dict[str, list[OwnRow]] = {status: [] for status in STATUS_TITLES}
    for row in rows:
        columns[ticket_lane(row.ticket.state, states)].append(row)
    return columns


def create_router(ctx: TasksContext) -> APIRouter:
    router = APIRouter()

    @router.post("/content")
    async def content(request: Request, session: SessionDep) -> Response:
        fields = await posted(request, session, "content", "back")

        def handle() -> Response:
            source = ctx.own_tickets
            if source is None:
                # Ohne Anbindung an Azure DevOps gibt es die Wahl nicht.
                raise StarletteHTTPException(status_code=404)
            wanted = fields["content"]
            if wanted not in CONTENTS:
                raise StarletteHTTPException(status_code=400)
            user = session.user
            before = ctx.options.set_content(user.id, wanted)
            shown = with_tickets(wanted)
            # Im Protokoll steht, ob jemand seine Tickets zeigt, nicht jeder Wechsel der Ansicht.
            if with_tickets(before) != shown:
                ctx.note(
                    request,
                    session,
                    "Aufgaben: eigene Tickets anzeigen"
                    if shown
                    else "Aufgaben: eigene Tickets ausblenden",
                    user.username,
                )
                # Eingeschaltet wird frisch gelesen; ausgeschaltet bleibt nichts gemerkt.
                source.forget(user.id)
            target = back_target(fields["back"], f"{PREFIX}/").partition("#")[0]
            return RedirectResponse(target, status_code=303)

        return await run_in_threadpool(handle)

    return router
