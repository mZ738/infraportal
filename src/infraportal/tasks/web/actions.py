"""Aufgaben: Status, verantwortliche Person, Mitwirkende, Fortschritt, Checkliste, Kommentare.

Auch „Nur-Lesen“ darf an Aufgaben arbeiten, an denen er beteiligt ist: Die
verantwortliche Person ändert den Status; sie und die Mitwirkenden haken
Punkte ab, kommentieren und setzen den Fortschritt. Der ``AccessGuard`` lässt genau diese Wege
durch (``web/common.py``, ``_ASSIGNEE_POSTS``); geprüft wird hier mit ``ctx.may_status`` und
``ctx.may_work``.
"""

from __future__ import annotations

import re

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse, Response
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from ... import edits
from ...integrations.azuredevops.config import parse_work_item_id
from ...repository import Session
from ...tasklinks import after_choice
from ...ui.kit import SessionDep, posted
from .. import mentions
from ..models import (
    AFTER_TITLES,
    MAX_BLOCKERS,
    MAX_COMMENT,
    MAX_ITEM,
    MAX_WAITING,
    PROGRESS_CHOICES,
    STATUS_TITLES,
    BlockError,
    LimitError,
    Task,
    percent_text,
)
from .common import (
    PREFIX,
    TAB_DETAILS,
    TAB_LINKS,
    back_target,
    digits,
    recorded,
    shortened,
    task_page,
    with_message,
)
from .context import TasksContext


def create_router(ctx: TasksContext) -> APIRouter:
    router = APIRouter()
    repository = ctx.repository
    note = ctx.note
    load = ctx.load

    def require_status(request: Request, session: Session, task: Task) -> None:
        if not ctx.may_status(request, session, task):
            raise StarletteHTTPException(status_code=403)

    def require_lead(request: Request, session: Session) -> None:
        """Rolle „Benutzer“ oder Leitung eines Sachgebiets; welches, prüft ``require_edit``."""
        if not ctx.may_create(request, session):
            raise StarletteHTTPException(status_code=403)

    def require_edit(request: Request, session: Session, task: Task) -> None:
        if not ctx.may_edit(request, session, task):
            raise StarletteHTTPException(status_code=403)

    def require_work(request: Request, session: Session, task: Task) -> None:
        if not ctx.may_work(request, session, task):
            raise StarletteHTTPException(status_code=403)

    def done(
        task: Task,
        raw_back: str,
        message: str,
        tab: str = "",
        background: BackgroundTask | None = None,
    ) -> Response:
        """Zurück zur Aufgabe, mit Meldung und dem Reiter des Formulars vorn (kein Sprungziel)."""
        target = back_target(raw_back, task_page(task.id, tab))
        return RedirectResponse(
            with_message(target, message), status_code=303, background=background
        )

    @router.post("/{task_id}/status")
    async def status(request: Request, task_id: int, session: SessionDep) -> Response:
        fields = await posted(request, session, "status", "waiting_for", "back")

        def handle() -> Response:
            task = load(task_id)
            require_status(request, session, task)
            new = fields["status"]
            if new not in STATUS_TITLES:
                raise StarletteHTTPException(status_code=400)
            waiting = " ".join(fields["waiting_for"].split())[:MAX_WAITING]
            if not waiting and new == task.status:
                waiting = task.waiting_for
            successor = repository.set_status(
                task,
                new,
                waiting,
                actor=session.user.username,
                now=ctx.now(),
                actor_id=session.user.id,
                today=ctx.today(),
            )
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

    @router.post("/{task_id}/assign")
    async def assign(request: Request, task_id: int, session: SessionDep) -> Response:
        require_lead(request, session)
        fields = await posted(request, session, "assignee", "back")

        def handle() -> Response:
            task = load(task_id)
            require_edit(request, session, task)
            # Ohne Person geht es nicht mehr: „niemand“ wird
            # abgelehnt, auch beim Ziehen im Board.
            assignee = digits(fields["assignee"])
            if assignee is None:
                raise StarletteHTTPException(status_code=400)
            if assignee != task.assignee_id and all(
                p.id != assignee for p in ctx.candidates(task.team)
            ):
                raise StarletteHTTPException(status_code=400)
            labels = ctx.labels()
            repository.set_assignee(
                task,
                assignee,
                actor=session.user.username,
                now=ctx.now(),
                labels=labels,
                actor_id=session.user.id,
            )
            note(
                request,
                session,
                "Aufgabe: verantwortliche Person ändern",
                f"#{task.id}: {labels.get(assignee, '')}",
            )
            background = ctx.announce(task.id, task.assignee_id, session, ())
            return done(task, fields["back"], "assigned", background=background)

        return await run_in_threadpool(handle)

    # --- Blockiert (seit 3.65.0) -------------------------------------------------------------

    @router.post("/{task_id}/blocked")
    async def blocked(request: Request, task_id: int, session: SessionDep) -> Response:
        """Blockieren, ändern oder aufheben (``action=unblock``); wer den Status ändern darf.
        Abhängige Aufgaben als Nummern („12, #15, #tasks/16“), nur sichtbare. Seit 3.70.0
        dazu ``ticket``: die Nummer eines Tickets in Azure DevOps, auf das sie wartet."""
        fields = await posted(request, session, "reason", "blockers", "ticket", "action", "back")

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
            try:
                repository.set_blocked(
                    task, reason, ids, actor=session.user.username, now=ctx.now(), ticket=ticket
                )
            except BlockError as error:
                return done(task, fields["back"], error.code, TAB_DETAILS)
            if lifting:
                note(request, session, "Aufgabe: Blockade aufheben", f"#{task.id}")
                return done(task, fields["back"], "unblocked", TAB_DETAILS)
            note(request, session, "Aufgabe: blockieren", f"#{task.id}")
            return done(task, fields["back"], "blocked", TAB_DETAILS)

        return await run_in_threadpool(handle)

    # --- Mitwirkende (Rolle „Benutzer“) ----------------------------------------------------

    @router.post("/{task_id}/contributors")
    async def contributor_add(request: Request, task_id: int, session: SessionDep) -> Response:
        require_lead(request, session)
        fields = await posted(request, session, "user")

        def handle() -> Response:
            task = load(task_id)
            require_edit(request, session, task)
            user_id = digits(fields["user"])
            # Wählbar wie die verantwortliche Person; sie selbst wirkt nicht zusätzlich mit.
            if (
                user_id is None
                or user_id == task.assignee_id
                or all(p.id != user_id for p in ctx.candidates(task.team))
            ):
                raise StarletteHTTPException(status_code=400)
            labels = ctx.labels()
            try:
                added = repository.add_contributor(
                    task,
                    user_id,
                    actor=session.user.username,
                    now=ctx.now(),
                    labels=labels,
                    actor_id=session.user.id,
                )
            except LimitError:
                return done(task, "", "limit", TAB_DETAILS)
            if not added:
                return done(task, "", "contributor_same", TAB_DETAILS)
            note(
                request,
                session,
                "Aufgabe: Mitwirkende hinzufügen",
                f"#{task.id}: {labels.get(user_id, '')}",
            )
            background = ctx.announce(task.id, task.assignee_id, session, (user_id,))
            return done(task, "", "contributor_added", TAB_DETAILS, background)

        return await run_in_threadpool(handle)

    @router.post("/{task_id}/contributors/{user_id}/remove")
    async def contributor_remove(
        request: Request, task_id: int, user_id: int, session: SessionDep
    ) -> Response:
        require_lead(request, session)
        await posted(request, session)

        def handle() -> Response:
            task = load(task_id)
            require_edit(request, session, task)
            labels = ctx.labels()
            removed = repository.remove_contributor(
                task, user_id, actor=session.user.username, now=ctx.now(), labels=labels
            )
            if not removed:
                raise StarletteHTTPException(status_code=404)
            note(
                request,
                session,
                "Aufgabe: Mitwirkende entfernen",
                f"#{task.id}: {labels.get(user_id, '')}",
            )
            return done(task, "", "contributor_removed", TAB_DETAILS)

        return await run_in_threadpool(handle)

    # --- Fortschritt -----------------------------------------------------------------------

    @router.post("/{task_id}/progress")
    async def progress(request: Request, task_id: int, session: SessionDep) -> Response:
        """Fortschritt von Hand, nur ohne Checkliste: verantwortliche Person, Mitwirkende
        (auch „Nur-Lesen“) und Rolle „Benutzer“."""
        fields = await posted(request, session, "progress", "back")

        def handle() -> Response:
            task = load(task_id)
            require_work(request, session, task)
            value = digits(fields["progress"])
            if value is None or value not in PROGRESS_CHOICES:
                raise StarletteHTTPException(status_code=400)
            if task.progress_computed:
                return done(task, fields["back"], "progress_locked")
            if task.is_done:
                return done(task, fields["back"], "progress_done")
            repository.set_progress(task, value, actor=session.user.username, now=ctx.now())
            if value != task.progress:
                note(
                    request,
                    session,
                    "Aufgabe: Fortschritt ändern",
                    f"#{task.id}: {percent_text(task.progress)} → {percent_text(value)}",
                )
            return done(task, fields["back"], "progress")

        return await run_in_threadpool(handle)

    @router.post("/{task_id}/recurrence/stop")
    async def recurrence_stop(request: Request, task_id: int, session: SessionDep) -> Response:
        """„Wiederholung beenden“: dasselbe wie „keine“ im Formular, mit einem Klick."""
        require_lead(request, session)
        await posted(request, session)

        def handle() -> Response:
            task = load(task_id)
            require_edit(request, session, task)
            if task.recurrence:
                repository.stop_recurrence(task, actor=session.user.username, now=ctx.now())
                note(request, session, "Aufgabe: Wiederholung beenden", f"#{task.id}")
            return done(task, "", "recurrence_stopped", TAB_DETAILS)

        return await run_in_threadpool(handle)

    # --- Checkliste ------------------------------------------------------------------------

    @router.post("/{task_id}/checklist")
    async def item_add(request: Request, task_id: int, session: SessionDep) -> Response:
        require_lead(request, session)
        fields = await posted(request, session, "text")

        def handle() -> Response:
            task = load(task_id)
            require_edit(request, session, task)
            text = " ".join(fields["text"].split())
            if not text or len(text) > MAX_ITEM:
                return done(task, "", "empty")
            try:
                repository.add_item(task.id, text, now=ctx.now(), actor=session.user.username)
            except LimitError:
                return done(task, "", "limit")
            note(request, session, "Aufgabe: Checkliste ergänzen", f"#{task.id}")
            return done(task, "", "item_added")

        return await run_in_threadpool(handle)

    @router.post("/{task_id}/checklist/{item_id}/edit")
    async def item_edit(
        request: Request, task_id: int, item_id: int, session: SessionDep
    ) -> Response:
        """Seit 4.14.0: den Text eines Punkts ändern; Haken, Platz und Ticket bleiben."""
        require_lead(request, session)
        fields = await posted(request, session, "text", edits.SEEN)

        def stored() -> dict[str, str]:
            for item in repository.checklist(task_id):
                if item.id == item_id:
                    return {"text": item.text}
            raise StarletteHTTPException(status_code=404)

        def again(message: str) -> Response:
            """Das Feld bleibt offen: zurück in den Bearbeitungszustand des Punkts."""
            target = f"{task_page(task_id)}?edit={item_id}"
            return RedirectResponse(with_message(target, message), status_code=303)

        def handle() -> Response:
            task = load(task_id)
            require_edit(request, session, task)
            text = " ".join(fields["text"].split())
            if not text or len(text) > MAX_ITEM:
                stored()
                return again("empty")
            item = f"tasks/item/{item_id}"
            try:
                with edits.guard(ctx.database, item, stored, fields, {"text": "Text"}, session):
                    old = repository.rename_item(task.id, item_id, text, now=ctx.now())
            except edits.EditConflictError:
                return again("item_changed")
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

    @router.post("/{task_id}/checklist/{item_id}/toggle")
    async def item_toggle(
        request: Request, task_id: int, item_id: int, session: SessionDep
    ) -> Response:
        fields = await posted(request, session, "back")

        def handle() -> Response:
            task = load(task_id)
            require_work(request, session, task)
            item = repository.toggle_item(
                task.id, item_id, now=ctx.now(), actor=session.user.username
            )
            if item is None:
                raise StarletteHTTPException(status_code=404)
            action = "abhaken" if item.done else "Haken entfernen"
            note(request, session, f"Aufgabe: Punkt {action}", f"#{task.id}")
            target = back_target(fields["back"], f"{PREFIX}/{task.id}#checkliste")
            return RedirectResponse(target, status_code=303)

        return await run_in_threadpool(handle)

    @router.post("/{task_id}/checklist/{item_id}/move")
    async def item_move(
        request: Request, task_id: int, item_id: int, session: SessionDep
    ) -> Response:
        require_lead(request, session)
        fields = await posted(request, session, "direction")

        def handle() -> Response:
            task = load(task_id)
            require_edit(request, session, task)
            if fields["direction"] not in ("up", "down"):
                raise StarletteHTTPException(status_code=400)
            moved = repository.move_item(
                task.id, item_id, up=fields["direction"] == "up", now=ctx.now()
            )
            if moved:
                note(request, session, "Aufgabe: Checkliste sortieren", f"#{task.id}")
            return RedirectResponse(f"{PREFIX}/{task.id}#checkliste", status_code=303)

        return await run_in_threadpool(handle)

    @router.post("/{task_id}/checklist/{item_id}/delete")
    async def item_delete(
        request: Request, task_id: int, item_id: int, session: SessionDep
    ) -> Response:
        require_lead(request, session)
        await posted(request, session)

        def handle() -> Response:
            task = load(task_id)
            require_edit(request, session, task)
            # Seit 3.71.0: der Eintrag in der Transaktion der Löschung. Sie schreibt ihn
            # auch, wenn sie nichts trifft; deshalb vorher prüfen (bisher: 404 ohne Eintrag).
            if not any(item.id == item_id for item in repository.checklist(task.id)):
                raise StarletteHTTPException(status_code=404)
            with recorded(note, request, session, "Aufgabe: Punkt löschen", f"#{task.id}"):
                repository.delete_item(task.id, item_id, now=ctx.now(), actor=session.user.username)
            return done(task, "", "item_deleted")

        return await run_in_threadpool(handle)

    # --- Kommentare ------------------------------------------------------------------------

    @router.post("/{task_id}/comments")
    async def comment_add(request: Request, task_id: int, session: SessionDep) -> Response:
        fields = await posted(request, session, "text")

        def handle() -> Response:
            task = load(task_id)
            require_work(request, session, task)
            text = fields["text"].replace("\r\n", "\n").strip()
            if not text or len(text) > MAX_COMMENT:
                return done(task, "", "empty")
            # Erwähnen lässt sich, wer im Team der Aufgabe wählbar ist und sie damit sieht.
            found = mentions.find(text, ctx.candidates(task.team))
            try:
                repository.add_comment(
                    task.id,
                    author_id=session.user.id,
                    author_name=session.user.label,
                    text=text,
                    now=ctx.now(),
                    mentions=found,
                )
            except LimitError:
                return done(task, "", "limit")
            note(request, session, "Aufgabe: kommentieren", f"#{task.id}")
            background, silent = ctx.announce_mentions(task, session, [m.user_id for m in found])
            message = "comment_silent" if silent else "comment_added"
            return done(task, "", message, background=background)

        return await run_in_threadpool(handle)

    @router.post("/{task_id}/comments/{comment_id}/delete")
    async def comment_delete(
        request: Request, task_id: int, comment_id: int, session: SessionDep
    ) -> Response:
        await posted(request, session)

        def handle() -> Response:
            task = load(task_id)
            require_work(request, session, task)
            comment = repository.comment(task.id, comment_id)
            if comment is None:
                raise StarletteHTTPException(status_code=404)
            # Nur der Verfasser löscht seinen Kommentar, auch nicht ein Admin.
            if comment.author_id != session.user.id:
                raise StarletteHTTPException(status_code=403)
            # Seit 3.71.0: der Eintrag in der Transaktion der Löschung.
            with recorded(note, request, session, "Aufgabe: Kommentar löschen", f"#{task.id}"):
                repository.delete_comment(task.id, comment.id)
            return done(task, "", "comment_deleted")

        return await run_in_threadpool(handle)

    # --- Tickets, von Hand vermerkt (seit 3.51.0) ------------------------------------------

    @router.post("/{task_id}/tickets")
    async def ticket_add(request: Request, task_id: int, session: SessionDep) -> Response:
        fields = await posted(request, session, "number", "checklist", "after")

        def handle() -> Response:
            task = load(task_id)
            require_work(request, session, task)
            number = ctx.ticket_digits.number(fields["number"])
            if number is None:
                return done(task, "", "ticket_invalid", TAB_LINKS)
            # Was das Portal selbst angelegt hat, steht schon in der Liste.
            created = ctx.tickets_of(task.id) if ctx.tickets_of is not None else []
            if any(ticket.work_item_id == number for ticket in created):
                return done(task, "", "ticket_same", TAB_LINKS)
            try:
                added = repository.add_noted_ticket(
                    task.id,
                    number,
                    actor=session.user.username,
                    by=session.user.label,
                    now=ctx.now(),
                )
            except LimitError:
                return done(task, "", "limit", TAB_LINKS)
            if not added:
                return done(task, "", "ticket_same", TAB_LINKS)
            note(request, session, "Aufgabe: Ticket vermerken", f"#{task.id}: {number}")
            # Seit 3.59.0: auf Wunsch als Punkt der Checkliste, der sich mit dem Ticket abhakt.
            as_item = fields["checklist"] == "1"
            title = ""
            if as_item and ctx.ticket_facts is not None:
                facts = (ctx.ticket_facts([number]) or {}).get(number)
                title = facts.title if facts is not None else ""
            fits = repository.ticket_options(
                task.id,
                number,
                title,
                as_item=as_item,
                after=after_choice(fields["after"]),
                actor=session.user.username,
                now=ctx.now(),
            )
            return done(task, "", "ticket_noted" if fits else "ticket_noted_full", TAB_LINKS)

        return await run_in_threadpool(handle)

    @router.post("/{task_id}/after-tickets")
    async def after_tickets(request: Request, task_id: int, session: SessionDep) -> Response:
        """Seit 3.59.0: was geschieht, wenn ein Ticket den letzten offenen Punkt abhakt."""
        fields = await posted(request, session, "after")

        def handle() -> Response:
            task = load(task_id)
            require_edit(request, session, task)
            if fields["after"] not in AFTER_TITLES:
                raise StarletteHTTPException(status_code=400)
            repository.set_after_tickets(
                task, fields["after"], actor=session.user.username, now=ctx.now()
            )
            note(
                request,
                session,
                "Aufgabe: Nach den Tickets",
                f"#{task.id}: {AFTER_TITLES[fields['after']]}",
            )
            return done(task, "", "after_saved")

        return await run_in_threadpool(handle)

    @router.post("/{task_id}/tickets/{number}/delete")
    async def ticket_delete(
        request: Request, task_id: int, number: int, session: SessionDep
    ) -> Response:
        await posted(request, session)

        def handle() -> Response:
            task = load(task_id)
            require_work(request, session, task)
            # Seit 3.71.0: der Eintrag in der Transaktion der Löschung. Sie schreibt ihn
            # auch, wenn sie nichts trifft; deshalb vorher prüfen (bisher: 404 ohne Eintrag).
            if not any(t.number == number for t in repository.noted_tickets(task.id)):
                raise StarletteHTTPException(status_code=404)
            with recorded(
                note, request, session, "Aufgabe: Ticketvermerk entfernen", f"#{task.id}: {number}"
            ):
                repository.remove_noted_ticket(
                    task.id, number, actor=session.user.username, now=ctx.now()
                )
            return done(task, "", "ticket_removed", TAB_LINKS)

        return await run_in_threadpool(handle)

    return router
