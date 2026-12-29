"""Aufgaben: Vorlagen an der Aufgabe (seit 3.63.0).

Punkte einer Checklisten-Vorlage in eine Aufgabe einfügen und eine Aufgabe oder ihre Checkliste
als Vorlage speichern. Die Seite „Vorlagen“ selbst steht in ``presets.py``.
"""

from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from ... import fielderrors
from ...repository import Session
from ...ui.kit import SessionDep, posted
from ..models import LimitError, Task
from ..presets import MAX_DUE_DAYS, MAX_NAME, TaskPresetInput
from ..recurrence import sets_day
from .common import PREFIX, digits
from .context import TasksContext
from .presets import HOME, PRESET_TITLES, clean_name


def create_router(ctx: TasksContext) -> APIRouter:
    router = APIRouter()
    presets = ctx.presets
    render = ctx.render
    note = ctx.note

    def require_lead(request: Request, session: Session) -> None:
        """Rolle „Benutzer“ oder Leitung eines Sachgebiets; welches, prüft ``require_edit``."""
        if not ctx.may_create(request, session):
            raise StarletteHTTPException(status_code=403)

    def require_edit(request: Request, session: Session, task: Task) -> None:
        if not ctx.may_edit(request, session, task):
            raise StarletteHTTPException(status_code=403)

    def plain_items(task: Task) -> tuple[tuple[str, ...], int]:
        """Punkte der Aufgabe für eine Vorlage. An ein Ticket gebundene bleiben weg: Die Bindung
        gilt für genau dieses Ticket. Zurück: die Punkte und die Zahl der ausgelassenen."""
        checklist = ctx.repository.checklist(task.id)
        kept = tuple(item.text for item in checklist if item.ticket is None)
        return kept, len(checklist) - len(kept)

    def due_days_of(task: Task) -> int | None:
        """Abstand zwischen Anlegen und Fälligkeit in Tagen, mindestens 0. Ein Takt mit eigener
        Regel (Wochentag, Patchday) bestimmt die Fälligkeit selbst."""
        if task.due_on is None or sets_day(task.recurrence):
            return None
        return min(max((task.due_on - task.created_at.date()).days, 0), MAX_DUE_DAYS)

    def from_task_page(
        request: Request,
        session: Session,
        task: Task,
        kind: str,
        *,
        name: str,
        error: fielderrors.FormError | None = None,
        status_code: int = 200,
    ) -> Response:
        items, skipped = plain_items(task)
        return render(
            request,
            "preset_from_task.html",
            session,
            status_code=status_code,
            task=task,
            kind=kind,
            items=items,
            skipped=skipped,
            due_days=due_days_of(task),
            preset_name=name,
            max_name=MAX_NAME,
            error=error,
            titles=PRESET_TITLES,
        )

    @router.post("/{task_id}/checklist/from-template")
    async def checklist_insert(request: Request, task_id: int, session: SessionDep) -> Response:
        require_lead(request, session)
        fields = await posted(request, session, "preset")

        def handle() -> Response:
            task = ctx.load(task_id)
            require_edit(request, session, task)
            target = f"{PREFIX}/{task.id}"
            wanted = digits(fields["preset"])
            preset = presets.checklist(wanted) if wanted is not None else None
            # Eine Vorlage gilt für ihr Sachgebiet; eine fremde gibt es hier nicht.
            if preset is None or preset.team.casefold() != task.team.casefold():
                return RedirectResponse(f"{target}?msg=preset_missing", status_code=303)
            try:
                count = ctx.repository.add_items(
                    task.id, preset.items, now=ctx.now(), actor=session.user.username
                )
            except LimitError:
                return RedirectResponse(f"{target}?msg=preset_limit", status_code=303)
            note(
                request,
                session,
                "Aufgabe: Checkliste aus Vorlage",
                f"#{task.id}: „{preset.name}“, {count} Punkte",
            )
            return RedirectResponse(f"{target}?msg=preset_inserted", status_code=303)

        return await run_in_threadpool(handle)

    @router.get("/{task_id}/checklist/template", response_class=HTMLResponse)
    def checklist_store_form(request: Request, task_id: int, session: SessionDep) -> Response:
        require_lead(request, session)
        task = ctx.load(task_id)
        require_edit(request, session, task)
        return from_task_page(request, session, task, "checklist", name=task.title[:MAX_NAME])

    @router.post("/{task_id}/checklist/template")
    async def checklist_store(request: Request, task_id: int, session: SessionDep) -> Response:
        require_lead(request, session)
        fields = await posted(request, session, "name")

        def handle() -> Response:
            task = ctx.load(task_id)
            require_edit(request, session, task)
            items, _skipped = plain_items(task)
            try:
                if not items:
                    raise fielderrors.FormError.one(
                        "name", "Die Aufgabe hat keine Punkte, die sich speichern lassen."
                    )
                try:
                    name = clean_name(fields["name"])
                    preset_id = presets.save_checklist(
                        None,
                        team=task.team,
                        name=name,
                        items=items,
                        actor=session.user.username,
                        now=ctx.now(),
                    )
                except ValueError as exc:
                    raise fielderrors.FormError.one("name", str(exc)) from exc
            except fielderrors.FormError as exc:
                return from_task_page(
                    request,
                    session,
                    task,
                    "checklist",
                    name=fields["name"],
                    error=exc,
                    status_code=400,
                )
            note(
                request,
                session,
                "Checklisten-Vorlage anlegen",
                f"#{preset_id} {name} ({task.team}), aus Aufgabe #{task.id}",
            )
            return RedirectResponse(
                f"{HOME}?team={quote(task.team, safe='')}&msg=preset_saved#checklisten",
                status_code=303,
            )

        return await run_in_threadpool(handle)

    @router.get("/{task_id}/template", response_class=HTMLResponse)
    def task_store_form(request: Request, task_id: int, session: SessionDep) -> Response:
        require_lead(request, session)
        task = ctx.load(task_id)
        require_edit(request, session, task)
        return from_task_page(request, session, task, "task", name=task.title[:MAX_NAME])

    @router.post("/{task_id}/template")
    async def task_store(request: Request, task_id: int, session: SessionDep) -> Response:
        require_lead(request, session)
        fields = await posted(request, session, "name")

        def handle() -> Response:
            task = ctx.load(task_id)
            require_edit(request, session, task)
            items, _skipped = plain_items(task)
            try:
                name = clean_name(fields["name"])
                preset_id = presets.save_from_task(
                    TaskPresetInput(
                        team=task.team,
                        name=name,
                        title=task.title,
                        description=task.description,
                        priority=task.priority,
                        tenants=task.tenants,
                        recurrence=task.recurrence,
                        due_days=due_days_of(task),
                    ),
                    items,
                    actor=session.user.username,
                    now=ctx.now(),
                )
            except ValueError as exc:
                return from_task_page(
                    request,
                    session,
                    task,
                    "task",
                    name=fields["name"],
                    error=fielderrors.FormError.one("name", str(exc)),
                    status_code=400,
                )
            note(
                request,
                session,
                "Aufgabenvorlage anlegen",
                f"#{preset_id} {name} ({task.team}), aus Aufgabe #{task.id}",
            )
            return RedirectResponse(
                f"{HOME}?team={quote(task.team, safe='')}&msg=preset_saved#aufgaben",
                status_code=303,
            )

        return await run_in_threadpool(handle)

    return router
