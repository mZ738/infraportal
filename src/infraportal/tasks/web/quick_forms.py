"""Aufgaben: die kleinen Formulare auf der Seite einer Aufgabe, in denen Text steht.

Status mit „Wartet auf“, „Blockiert“ und der Text eines Punkts der Checkliste. Hat jemand
anderes inzwischen gespeichert, kommt die Seite der Aufgabe mit den eigenen Eingaben zurück.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from ... import edits
from ...integrations.azuredevops.config import parse_work_item_id
from ...repository import Session
from ...ui.kit import SessionDep, posted
from ..models import (
    MAX_BLOCKERS,
    MAX_ITEM,
    MAX_WAITING,
    STATUS_TITLES,
    BlockError,
    ChecklistItem,
    Task,
)
from .common import TAB_DETAILS, done, shortened, task_page, with_message
from .context import TasksContext

STATUS_FIELDS = {"status": edits.Field("Status", STATUS_TITLES), "waiting_for": "Wartet auf"}
BLOCKED_FIELDS = {
    "blocked-reason": "Blockiert, Grund",
    "blockers": "Abhängig von Aufgaben",
    "blocked-ticket": "Wartet auf Ticket",
}
ITEM_FIELDS = {"item-edit": "Text des Punkts"}


def numbers_value(numbers: Iterable[str | int]) -> str:
    return ", ".join(str(number) for number in sorted({int(number) for number in numbers}))


def status_values(task: Task) -> dict[str, str]:
    return {"status": task.status, "waiting_for": task.waiting_for}


def blocked_values(task: Task) -> dict[str, str]:
    return {
        "blocked-reason": " ".join(task.blocked_reason.split()),
        "blockers": numbers_value(task.blocker_ids),
        "blocked-ticket": str(task.blocked_ticket or ""),
    }


def item_values(item: ChecklistItem) -> dict[str, str]:
    return {"item-edit": item.text}


def form_marks(
    task: Task, checklist: Iterable[ChecklistItem], editing: int | None
) -> dict[str, str]:
    """Die Prüfsummen für die Formulare der Seite, je Formular eine Zeile."""
    edited = (edits.mark(item_values(item)) for item in checklist if item.id == editing)
    return {
        "status": edits.mark(status_values(task)),
        "blocked": edits.mark(blocked_values(task)),
        "item": next(edited, ""),
    }


def create_router(ctx: TasksContext, view: Callable[..., Response]) -> APIRouter:
    """``view``: (Anfrage, Sitzung, Aufgabe, error=…, tab=…, editing=…) → Seite der Aufgabe."""
    router = APIRouter()
    repository = ctx.repository
    note = ctx.note
    load = ctx.load

    def require_status(request: Request, session: Session, task: Task) -> None:
        if not ctx.may_status(request, session, task):
            raise StarletteHTTPException(status_code=403)

    @router.post("/{task_id}/status")
    async def status(request: Request, task_id: int, session: SessionDep) -> Response:
        fields = await posted(request, session, "status", "waiting_for", "back", edits.SEEN)

        def handle() -> Response:
            task = load(task_id)
            require_status(request, session, task)
            new = fields["status"]
            if new not in STATUS_TITLES:
                raise StarletteHTTPException(status_code=400)
            waiting = " ".join(fields["waiting_for"].split())[:MAX_WAITING]
            if not waiting and new == task.status:
                waiting = task.waiting_for
            try:
                with edits.guard(
                    ctx.database,
                    f"tasks/status/{task_id}",
                    lambda: status_values(load(task_id)),
                    fields,
                    STATUS_FIELDS,
                    session,
                ):
                    task = load(task_id)
                    successor = repository.set_status(
                        task,
                        new,
                        waiting,
                        actor=session.user.username,
                        now=ctx.now(),
                        actor_id=session.user.id,
                        today=ctx.today(),
                    )
            except edits.EditConflictError as exc:
                return view(request, session, task_id, error=exc)
            note(
                request,
                session,
                "Aufgabe: Status ändern",
                f"#{task.id}: {STATUS_TITLES[task.status]} → {STATUS_TITLES[new]}",
            )
            if successor is None:
                return done(task, fields["back"], "status")
            # Wiederkehrende Aufgabe (Stufe 4): Die Folgeaufgabe entstand in derselben
            # Transaktion. Keine Sofortnachricht, sie steht in der Tagesübersicht.
            note(request, session, "Aufgabe: Folgeaufgabe anlegen", f"#{task.id} → #{successor}")
            return done(task, fields["back"], "recurred")

        return await run_in_threadpool(handle)

    # --- Blockiert (seit 3.65.0) -------------------------------------------------------------

    @router.post("/{task_id}/blocked")
    async def blocked(request: Request, task_id: int, session: SessionDep) -> Response:
        """Blockieren, ändern oder aufheben (``action=unblock``); wer den Status ändern darf.
        Abhängige Aufgaben als Nummern („12, #15, #tasks/16“), nur sichtbare. Seit 3.70.0
        dazu ``ticket``: die Nummer eines Tickets in Azure DevOps, auf das sie wartet."""
        fields = await posted(
            request, session, "reason", "blockers", "ticket", "action", "back", edits.SEEN
        )

        def handle() -> Response:
            task = load(task_id)
            require_status(request, session, task)
            lifting = fields["action"] == "unblock"
            reason = "" if lifting else fields["reason"]
            if not lifting and not " ".join(reason.split()):
                return done(task, fields["back"], "blocked_reason", TAB_DETAILS)
            numbers = [] if lifting else re.findall(r"\d+", fields["blockers"])
            if len(numbers) > MAX_BLOCKERS:
                return done(task, fields["back"], "blocked_many", TAB_DETAILS)
            ids = sorted({int(number) for number in numbers if len(number) <= 9})
            try:
                ticket = None if lifting else parse_work_item_id(fields["ticket"])
            except ValueError:
                return done(task, fields["back"], "blocked_ticket", TAB_DETAILS)
            if any(repository.get(number) is None for number in ids if number != task.id):
                return done(task, fields["back"], "blocked_missing", TAB_DETAILS)
            sent = {
                "blocked-reason": " ".join(fields["reason"].split()),
                "blockers": numbers_value(re.findall(r"\d{1,9}", fields["blockers"])),
                "blocked-ticket": fields["ticket"].strip().lstrip("#"),
                edits.SEEN: fields[edits.SEEN],
            }
            try:
                with edits.guard(
                    ctx.database,
                    f"tasks/blocked/{task_id}",
                    lambda: blocked_values(load(task_id)),
                    sent,
                    BLOCKED_FIELDS,
                    session,
                ):
                    task = load(task_id)
                    repository.set_blocked(
                        task, reason, ids, actor=session.user.username, now=ctx.now(), ticket=ticket
                    )
            except edits.EditConflictError as exc:
                return view(request, session, task_id, error=exc, tab=TAB_DETAILS)
            except BlockError as error:
                return done(task, fields["back"], error.code, TAB_DETAILS)
            if lifting:
                note(request, session, "Aufgabe: Blockade aufheben", f"#{task.id}")
                return done(task, fields["back"], "unblocked", TAB_DETAILS)
            note(request, session, "Aufgabe: blockieren", f"#{task.id}")
            return done(task, fields["back"], "blocked", TAB_DETAILS)

        return await run_in_threadpool(handle)

    @router.post("/{task_id}/checklist/{item_id}/edit")
    async def item_edit(
        request: Request, task_id: int, item_id: int, session: SessionDep
    ) -> Response:
        """Seit 4.14.0: den Text eines Punkts ändern; Haken, Platz und Ticket bleiben."""
        if not ctx.may_create(request, session):
            raise StarletteHTTPException(status_code=403)
        fields = await posted(request, session, "text", edits.SEEN)

        def stored() -> dict[str, str]:
            for item in repository.checklist(task_id):
                if item.id == item_id:
                    return item_values(item)
            raise StarletteHTTPException(status_code=404)

        def handle() -> Response:
            task = load(task_id)
            if not ctx.may_edit(request, session, task):
                raise StarletteHTTPException(status_code=403)
            text = " ".join(fields["text"].split())
            if not text or len(text) > MAX_ITEM:
                stored()
                # Das Feld bleibt offen: zurück in den Bearbeitungszustand des Punkts.
                target = f"{task_page(task_id)}?edit={item_id}"
                return RedirectResponse(with_message(target, "empty"), status_code=303)
            item = f"tasks/item/{item_id}"
            sent = {"item-edit": fields["text"], edits.SEEN: fields[edits.SEEN]}
            try:
                with edits.guard(ctx.database, item, stored, sent, ITEM_FIELDS, session):
                    old = repository.rename_item(task.id, item_id, text, now=ctx.now())
            except edits.EditConflictError as exc:
                return view(request, session, task_id, error=exc, editing=item_id)
            if old is None:
                raise StarletteHTTPException(status_code=404)
            if old == text:
                return done(task, "", "item_same")
            note(
                request,
                session,
                "Aufgabe: Punkt ändern",
                f"#{task.id}: „{shortened(old)}“ → „{shortened(text)}“",
            )
            return done(task, "", "item_saved")

        return await run_in_threadpool(handle)

    return router
