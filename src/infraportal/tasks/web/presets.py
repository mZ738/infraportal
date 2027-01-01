"""Aufgaben: Vorlagen für Aufgaben und Checklisten pflegen (seit 3.63.0).

Pflegen darf, wer im Sachgebiet der Vorlage Aufgaben anlegen darf: Rolle „Benutzer“ oder die
Leitung des Sachgebiets. Ansehen und nutzen kann jeder, der das Sachgebiet sieht.
"""

from __future__ import annotations

from contextlib import nullcontext
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from ... import edits, fielderrors
from ...repository import Session
from ...team_term import TERM
from ...teams import check_team
from ...ui.kit import SessionDep, posted
from ..models import (
    MAX_DESCRIPTION,
    MAX_ITEM,
    MAX_ITEMS,
    MAX_TITLE,
    PRIORITY_NORMAL,
    PRIORITY_TITLES,
)
from ..presets import (
    MAX_DUE_DAYS,
    MAX_NAME,
    ChecklistPreset,
    DuplicateNameError,
    PresetLimitError,
    TaskPreset,
    TaskPresetInput,
)
from ..recurrence import RULE_FIELDS, recurrence_fields, recurrence_from, sets_day
from .common import PREFIX, PRESET_TITLES, digits, recorded
from .context import TasksContext
from .edit_titles import checklist_preset_titles, task_preset_titles

HOME = f"{PREFIX}/templates"
MAX_TENANTS = 2000
_TASK_FIELDS = (
    "name",
    "team",
    "title",
    "description",
    "priority",
    "tenants",
    "recurrence",
    *RULE_FIELDS,
    "due_days",
    "checklist",
)
_CHECKLIST_FIELDS = ("name", "team", "items")


def clean_name(raw: str) -> str:
    name = " ".join(raw.split())
    if not name:
        raise ValueError("Bitte einen Namen für die Vorlage angeben.")
    if len(name) > MAX_NAME:
        raise ValueError(f"Höchstens {MAX_NAME} Zeichen.")
    return name


def parse_items(raw: str) -> tuple[str, ...]:
    """Punkte einer Checklisten-Vorlage: je Zeile einer, leere Zeilen zählen nicht."""
    items = [" ".join(line.split()) for line in raw.splitlines()]
    items = [item for item in items if item]
    if not items:
        raise ValueError("Bitte mindestens einen Punkt angeben, je Zeile einen.")
    if len(items) > MAX_ITEMS:
        raise ValueError(f"Höchstens {MAX_ITEMS} Punkte, es sind {len(items)}.")
    for number, item in enumerate(items, start=1):
        if len(item) > MAX_ITEM:
            raise ValueError(f"Punkt {number} ist zu lang: höchstens {MAX_ITEM} Zeichen.")
    return tuple(items)


def clean_tenants(raw: str) -> str:
    seen: dict[str, str] = {}
    for part in raw.split(","):
        value = " ".join(part.split())
        if value:
            seen.setdefault(value.casefold(), value)
    return ", ".join(seen.values())


def create_router(ctx: TasksContext) -> APIRouter:
    router = APIRouter()
    presets = ctx.presets
    render = ctx.render
    note = ctx.note

    def require_lead(request: Request, session: Session) -> None:
        """Rolle „Benutzer“ oder Leitung eines Sachgebiets; welches, prüft ``require_team``."""
        if not ctx.may_create(request, session):
            raise StarletteHTTPException(status_code=403)

    def require_team(request: Request, session: Session, team: str) -> None:
        if not ctx.may_team(request, session, team):
            raise StarletteHTTPException(status_code=403)

    def load_task(preset_id: int) -> TaskPreset:
        preset = presets.task(preset_id)
        if preset is None:
            raise StarletteHTTPException(status_code=404)
        return preset

    def load_checklist(preset_id: int) -> ChecklistPreset:
        preset = presets.checklist(preset_id)
        if preset is None:
            raise StarletteHTTPException(status_code=404)
        return preset

    def known_team(raw: str) -> str:
        """Ein Sachgebiet aus der Adresse, wenn der Benutzer es sieht; sonst leer."""
        wanted = " ".join(raw.split())[:200].casefold()
        return next((team for team in ctx.visible_teams() if team.casefold() == wanted), "")

    def team_from(request: Request, session: Session, raw: str) -> str:
        team = check_team(raw)
        if not ctx.may_team(request, session, team):
            raise ValueError(f"Bitte ein {TERM.one} wählen, das du leitest.")
        return team

    # --- Übersicht -------------------------------------------------------------------------

    @router.get("/templates", response_class=HTMLResponse)
    def overview(request: Request, session: SessionDep, team: str = "") -> Response:
        selected = known_team(team)
        return render(
            request,
            "presets.html",
            session,
            teams=ctx.visible_teams(),
            team=selected,
            task_presets=presets.tasks(selected),
            checklist_presets=presets.checklists(selected),
            may_manage=lambda own: ctx.may_team(request, session, own),
        )

    # --- Aufgabenvorlagen ------------------------------------------------------------------

    def task_page(
        request: Request,
        session: Session,
        *,
        preset: TaskPreset | None,
        values: dict[str, str],
        error: object = None,
        status_code: int = 200,
    ) -> Response:
        team = known_team(values["team"])
        return render(
            request,
            "preset_task_form.html",
            session,
            preset=preset,
            values=values,
            error=error,
            titles=PRESET_TITLES,
            # Zur Wahl stehen die Checklisten des gewählten Sachgebiets; ohne Sachgebiet alle
            # sichtbaren, das Portal prüft beim Speichern, ob sie zum Sachgebiet gehört.
            checklists=presets.checklists(team),
            team_known=bool(team),
            max_name=MAX_NAME,
            max_due_days=MAX_DUE_DAYS,
            status_code=status_code,
        )

    def task_input(request: Request, session: Session, fields: dict[str, str]) -> TaskPresetInput:
        collector = fielderrors.Collector()
        name = team = title = description = tenants = ""
        due_days: int | None = None
        checklist_id: int | None = None
        with collector.field("name"):
            name = clean_name(fields["name"])
        with collector.field("team"):
            team = team_from(request, session, fields["team"])
        with collector.field("title"):
            title = " ".join(fields["title"].split())
            if len(title) > MAX_TITLE:
                raise ValueError(f"Höchstens {MAX_TITLE} Zeichen.")
        with collector.field("description"):
            description = fields["description"].replace("\r\n", "\n").strip()
            if len(description) > MAX_DESCRIPTION:
                raise ValueError(f"Höchstens {MAX_DESCRIPTION} Zeichen.")
        with collector.field("tenants"):
            tenants = clean_tenants(fields["tenants"])
            if len(tenants) > MAX_TENANTS:
                raise ValueError(f"Höchstens {MAX_TENANTS} Zeichen.")
        priority = fields["priority"] if fields["priority"] in PRIORITY_TITLES else PRIORITY_NORMAL
        recurrence = ""
        with collector.field("recurrence"):
            recurrence = recurrence_from(fields)
        with collector.field("due_days"):
            raw = fields["due_days"].strip()
            if raw:
                due_days = digits(raw)
                if due_days is None or due_days > MAX_DUE_DAYS:
                    raise ValueError(f"Bitte eine ganze Zahl von 0 bis {MAX_DUE_DAYS} angeben.")
            elif recurrence and not sets_day(recurrence):
                raise ValueError(
                    "Eine wiederkehrende Aufgabe braucht eine Fälligkeit: bitte die Tage"
                    " angeben oder die Wiederholung auf „keine“ stellen."
                )
        with collector.field("checklist"):
            if fields["checklist"].strip():
                checklist_id = digits(fields["checklist"])
                found = presets.checklist(checklist_id) if checklist_id is not None else None
                if found is None:
                    raise ValueError("Bitte eine Checkliste aus der Liste wählen.")
                if team and found.team.casefold() != team.casefold():
                    raise ValueError(
                        f"Die Checkliste „{found.name}“ gehört zum {TERM.one} {found.team},"
                        f" nicht zu {team}."
                    )
        collector.raise_if_any()
        return TaskPresetInput(
            team=team,
            name=name,
            title=title,
            description=description,
            priority=priority,
            tenants=tenants,
            recurrence=recurrence,
            due_days=due_days,
            checklist_id=checklist_id,
        )

    def task_values(preset: TaskPreset) -> dict[str, str]:
        return {
            "name": preset.name,
            "team": preset.team,
            "title": preset.title,
            "description": preset.description,
            "priority": preset.priority,
            "tenants": preset.tenants,
            **recurrence_fields(preset.recurrence),
            "due_days": "" if preset.due_days is None else str(preset.due_days),
            "checklist": "" if preset.checklist_id is None else str(preset.checklist_id),
        }

    def save_task(
        request: Request, session: Session, preset: TaskPreset | None, fields: dict[str, str]
    ) -> Response:
        try:
            data = task_input(request, session, fields)
            guarded = (
                edits.guard(
                    ctx.database,
                    f"tasks/preset/{preset.id}",
                    lambda: task_values(load_task(preset.id)),
                    fields,
                    task_preset_titles(presets.checklists()),
                    session,
                )
                if preset
                else nullcontext()
            )
            try:
                with guarded:
                    preset_id = presets.save_task(
                        preset.id if preset else None,
                        data,
                        actor=session.user.username,
                        now=ctx.now(),
                    )
            except (DuplicateNameError, PresetLimitError) as exc:
                raise fielderrors.FormError({"name": str(exc)}) from exc
        except fielderrors.FormError as exc:
            values = exc.values if isinstance(exc, edits.EditConflictError) else fields
            return task_page(
                request,
                session,
                preset=preset,
                values=values,
                error=exc,
                status_code=exc.status_code,
            )
        action = "ändern" if preset else "anlegen"
        note(
            request, session, f"Aufgabenvorlage {action}", f"#{preset_id} {data.name} ({data.team})"
        )
        return RedirectResponse(
            f"{HOME}?team={_quote(data.team)}&msg=preset_saved#aufgaben", status_code=303
        )

    @router.get("/templates/tasks/new", response_class=HTMLResponse)
    def task_new_form(request: Request, session: SessionDep, team: str = "") -> Response:
        require_lead(request, session)
        values: dict[str, str] = dict.fromkeys(_TASK_FIELDS, "")
        values.update(team=known_team(team), priority=PRIORITY_NORMAL, **recurrence_fields(""))
        return task_page(request, session, preset=None, values=values)

    @router.post("/templates/tasks/new", response_class=HTMLResponse)
    async def task_new(request: Request, session: SessionDep) -> Response:
        require_lead(request, session)
        fields = await posted(request, session, *_TASK_FIELDS, max_fields=16)
        return await run_in_threadpool(save_task, request, session, None, fields)

    @router.get("/templates/tasks/{preset_id}/edit", response_class=HTMLResponse)
    def task_edit_form(request: Request, preset_id: int, session: SessionDep) -> Response:
        require_lead(request, session)
        preset = load_task(preset_id)
        require_team(request, session, preset.team)
        values = edits.marked(task_values(preset))
        return task_page(request, session, preset=preset, values=values)

    @router.post("/templates/tasks/{preset_id}/edit", response_class=HTMLResponse)
    async def task_edit(request: Request, preset_id: int, session: SessionDep) -> Response:
        require_lead(request, session)
        fields = await posted(request, session, *_TASK_FIELDS, edits.SEEN, max_fields=16)

        def handle() -> Response:
            preset = load_task(preset_id)
            require_team(request, session, preset.team)
            return save_task(request, session, preset, fields)

        return await run_in_threadpool(handle)

    @router.get("/templates/tasks/{preset_id}/delete", response_class=HTMLResponse)
    def task_delete_form(request: Request, preset_id: int, session: SessionDep) -> Response:
        require_lead(request, session)
        preset = load_task(preset_id)
        require_team(request, session, preset.team)
        return render(request, "preset_delete.html", session, kind="tasks", preset=preset)

    @router.post("/templates/tasks/{preset_id}/delete")
    async def task_delete(request: Request, preset_id: int, session: SessionDep) -> Response:
        require_lead(request, session)
        await posted(request, session)

        def handle() -> Response:
            preset = load_task(preset_id)
            require_team(request, session, preset.team)
            # Seit 3.71.0: der Eintrag in der Transaktion der Löschung.
            with recorded(
                note,
                request,
                session,
                "Aufgabenvorlage löschen",
                f"#{preset.id} {preset.name} ({preset.team})",
            ):
                presets.delete_task(preset.id)
            return RedirectResponse(
                f"{HOME}?team={_quote(preset.team)}&msg=preset_deleted#aufgaben", status_code=303
            )

        return await run_in_threadpool(handle)

    # --- Checklisten-Vorlagen --------------------------------------------------------------

    def checklist_page(
        request: Request,
        session: Session,
        *,
        preset: ChecklistPreset | None,
        values: dict[str, str],
        error: object = None,
        status_code: int = 200,
    ) -> Response:
        return render(
            request,
            "preset_checklist_form.html",
            session,
            preset=preset,
            values=values,
            error=error,
            titles=PRESET_TITLES,
            max_name=MAX_NAME,
            max_items=MAX_ITEMS,
            max_item=MAX_ITEM,
            status_code=status_code,
        )

    def checklist_values(preset: ChecklistPreset) -> dict[str, str]:
        return {"name": preset.name, "team": preset.team, "items": "\n".join(preset.items)}

    def save_checklist(
        request: Request,
        session: Session,
        preset: ChecklistPreset | None,
        fields: dict[str, str],
    ) -> Response:
        collector = fielderrors.Collector()
        name = team = ""
        items: tuple[str, ...] = ()
        with collector.field("name"):
            name = clean_name(fields["name"])
        with collector.field("team"):
            team = team_from(request, session, fields["team"])
        with collector.field("items"):
            items = parse_items(fields["items"])
        try:
            collector.raise_if_any()
            guarded = (
                edits.guard(
                    ctx.database,
                    f"tasks/checklist-preset/{preset.id}",
                    lambda: checklist_values(load_checklist(preset.id)),
                    fields,
                    checklist_preset_titles(),
                    session,
                )
                if preset
                else nullcontext()
            )
            try:
                with guarded:
                    preset_id = presets.save_checklist(
                        preset.id if preset else None,
                        team=team,
                        name=name,
                        items=items,
                        actor=session.user.username,
                        now=ctx.now(),
                    )
            except (DuplicateNameError, PresetLimitError) as exc:
                raise fielderrors.FormError({"name": str(exc)}) from exc
        except fielderrors.FormError as exc:
            values = exc.values if isinstance(exc, edits.EditConflictError) else fields
            return checklist_page(
                request,
                session,
                preset=preset,
                values=values,
                error=exc,
                status_code=exc.status_code,
            )
        action = "ändern" if preset else "anlegen"
        note(request, session, f"Checklisten-Vorlage {action}", f"#{preset_id} {name} ({team})")
        return RedirectResponse(
            f"{HOME}?team={_quote(team)}&msg=preset_saved#checklisten", status_code=303
        )

    @router.get("/templates/checklists/new", response_class=HTMLResponse)
    def checklist_new_form(request: Request, session: SessionDep, team: str = "") -> Response:
        require_lead(request, session)
        values: dict[str, str] = dict.fromkeys(_CHECKLIST_FIELDS, "")
        values["team"] = known_team(team)
        return checklist_page(request, session, preset=None, values=values)

    @router.post("/templates/checklists/new", response_class=HTMLResponse)
    async def checklist_new(request: Request, session: SessionDep) -> Response:
        require_lead(request, session)
        fields = await posted(request, session, *_CHECKLIST_FIELDS)
        return await run_in_threadpool(save_checklist, request, session, None, fields)

    @router.get("/templates/checklists/{preset_id}/edit", response_class=HTMLResponse)
    def checklist_edit_form(request: Request, preset_id: int, session: SessionDep) -> Response:
        require_lead(request, session)
        preset = load_checklist(preset_id)
        require_team(request, session, preset.team)
        values = edits.marked(checklist_values(preset))
        return checklist_page(request, session, preset=preset, values=values)

    @router.post("/templates/checklists/{preset_id}/edit", response_class=HTMLResponse)
    async def checklist_edit(request: Request, preset_id: int, session: SessionDep) -> Response:
        require_lead(request, session)
        fields = await posted(request, session, *_CHECKLIST_FIELDS, edits.SEEN)

        def handle() -> Response:
            preset = load_checklist(preset_id)
            require_team(request, session, preset.team)
            return save_checklist(request, session, preset, fields)

        return await run_in_threadpool(handle)

    @router.get("/templates/checklists/{preset_id}/delete", response_class=HTMLResponse)
    def checklist_delete_form(request: Request, preset_id: int, session: SessionDep) -> Response:
        require_lead(request, session)
        preset = load_checklist(preset_id)
        require_team(request, session, preset.team)
        return render(request, "preset_delete.html", session, kind="checklists", preset=preset)

    @router.post("/templates/checklists/{preset_id}/delete")
    async def checklist_delete(request: Request, preset_id: int, session: SessionDep) -> Response:
        require_lead(request, session)
        await posted(request, session)

        def handle() -> Response:
            preset = load_checklist(preset_id)
            require_team(request, session, preset.team)
            # Seit 3.71.0: der Eintrag in der Transaktion der Löschung.
            with recorded(
                note,
                request,
                session,
                "Checklisten-Vorlage löschen",
                f"#{preset.id} {preset.name} ({preset.team})",
            ):
                presets.delete_checklist(preset.id)
            return RedirectResponse(
                f"{HOME}?team={_quote(preset.team)}&msg=preset_deleted#checklisten",
                status_code=303,
            )

        return await run_in_threadpool(handle)

    return router


def _quote(value: str) -> str:
    return quote(value, safe="")
