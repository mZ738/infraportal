"""Tickets: Epics und Prüfung (nur Admins): Sachgebiete, Pflichtfelder, Probeanlage."""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from ...audit import note as audit_note
from ...integrations.azuredevops.client import AzureDevOpsError, WorkItemDraft
from ...repository import Session
from ...team_term import TERM
from ...ui.kit import SessionDep, posted, recorded, require_write
from ..form import description_html
from .common import _SET_BY_PORTAL, PREFIX, _int
from .context import TicketsContext


def admin_only(session: Session) -> None:
    if not session.user.is_admin:
        raise StarletteHTTPException(status_code=403)


def required_fields(ctx: TicketsContext, project: str) -> tuple[list[dict[str, object]], str]:
    """Pflichtfelder des Aufgabentyps im Projekt und ob das Portal sie füllt."""
    devops, due_field = ctx.devops, ctx.due_field
    if ctx.client is None or devops is None:
        return [], ""
    try:
        fields = ctx.client.type_fields(project, ctx.task_type())
    except AzureDevOpsError as exc:
        return [], str(exc)
    covered = {
        *_SET_BY_PORTAL,
        devops.description_field,
        *(name for name, _ in devops.fixed_fields),
    }
    if devops.tenant_field and devops.tenant:
        covered.add(devops.tenant_field)
    rows: list[dict[str, object]] = []
    for item in fields:
        if item.get("alwaysRequired") is not True:
            continue
        reference = item.get("referenceName")
        reference = reference if isinstance(reference, str) else ""
        default = item.get("defaultValue")
        allowed = item.get("allowedValues")
        rows.append(
            {
                "name": item.get("name") if isinstance(item.get("name"), str) else reference,
                "reference": reference,
                "default": "" if default is None else str(default)[:100],
                "allowed": [str(value)[:100] for value in allowed[:30]]
                if isinstance(allowed, list)
                else [],
                "covered": reference in covered,
                "form": bool(due_field) and reference.casefold() == due_field.casefold(),
            }
        )
    rows.sort(
        key=lambda row: (
            bool(row["covered"] or row["form"] or row["default"]),
            str(row["name"]),
        )
    )
    return rows, ""


def team_choices(ctx: TicketsContext) -> list[str]:
    """Wählbare Sachgebiete; ein schon zugeordnetes bleibt wählbar, auch wenn es fehlt."""
    found = list(ctx.teams() if ctx.teams is not None else [])
    known = {name.casefold() for name in found}
    return found + sorted({t for t in ctx.epics.teams().values() if t.casefold() not in known})


def check_page(
    ctx: TicketsContext,
    request: Request,
    session: Session,
    *,
    probe: tuple[bool, str] | None = None,
) -> Response:
    tree, tree_error = ctx.tree_or_error(fresh=True)
    projects: list[dict[str, object]] = []
    if tree is not None:
        for project in dict.fromkeys(tree.nodes[root].project for root in tree.roots):
            rows, error = required_fields(ctx, project)
            projects.append({"name": project, "fields": rows, "error": error})
    parents = (
        sorted(
            (node for node in tree.nodes.values() if ctx.config.is_parent(node.type)),
            key=lambda node: node.id,
        )
        if tree is not None
        else []
    )
    return ctx.render(
        request,
        "check.html",
        session,
        tree=tree,
        tree_error=tree_error,
        projects=projects,
        parents=parents,
        task_type=ctx.task_type(),
        probe=probe,
        epics=ctx.config.epics,
        epic_teams=ctx.epics.teams(),
        team_names=team_choices(ctx),
    )


def create_router(ctx: TicketsContext) -> APIRouter:
    router = APIRouter()

    @router.get("/check", response_class=HTMLResponse)
    def check(request: Request, session: SessionDep) -> Response:
        admin_only(session)
        return check_page(ctx, request, session)

    @router.post("/check/epics")
    async def assign_epics(request: Request, session: SessionDep) -> Response:
        """Sachgebiete der eingetragenen Epics (seit 4.4.0)."""
        admin_only(session)
        require_write(request)
        names = {number: f"team-{number}" for number in ctx.config.epics}
        values = await posted(request, session, *names.values(), max_fields=len(names) + 3)

        def handle() -> Response:
            allowed = {"", *team_choices(ctx)}
            before = ctx.epics.teams()
            changes = {
                number: values[name]
                for number, name in names.items()
                if values[name] != before.get(number, "")
            }
            if not allowed.issuperset(changes.values()):
                raise StarletteHTTPException(status_code=400)
            if changes:
                target = ", ".join(f"#{n}: {team or 'ohne'}" for n, team in changes.items())
                audited = target if len(target) <= 200 else target[:199] + "…"

                def note(request: Request, session: Session, action: str, target: str) -> None:
                    name = session.user.username
                    audit_note(request, ctx.audit, name, action, target=target)

                with recorded(note, request, session, f"Epics {TERM.dative} zuordnen", audited):
                    ctx.epics.assign(changes)
            return RedirectResponse(f"{PREFIX}/check?msg=epics_saved", status_code=303)

        return await run_in_threadpool(handle)

    @router.post("/check/probe", response_class=HTMLResponse)
    async def check_probe(request: Request, session: SessionDep) -> Response:
        """Probeanlage: Azure DevOps prüft die Aufgabe und speichert nichts (``validateOnly``)."""
        admin_only(session)
        require_write(request)
        values = await posted(request, session, "parent")

        def handle() -> Response:
            client = ctx.client
            tree, tree_error = ctx.tree_or_error()
            node = tree.get(_int(values["parent"])) if tree is not None else None
            if client is None or node is None or not ctx.config.is_parent(node.type):
                return check_page(
                    ctx, request, session, probe=(False, tree_error or "Bitte ein Element wählen.")
                )
            draft = WorkItemDraft(
                project=node.project,
                title="Probe aus dem Portal (wird nicht gespeichert)",
                description_html=description_html("Probe"),
                due_date=date.today() if ctx.due_field else None,
                parent_id=node.id,
                tags=("Probe",),
                area_path=node.area or None,
                iteration_path=node.iteration or None,
                work_item_type=ctx.config.task_type or None,
            )
            try:
                client.validate(draft)
            except AzureDevOpsError as exc:
                outcome = (False, str(exc))
            else:
                outcome = (True, f"Azure DevOps nimmt eine Aufgabe unter #{node.id} an.")
            audit_note(
                request,
                ctx.audit,
                session.user.username,
                "Probeanlage in Azure DevOps",
                target=f"unter #{node.id}",
                outcome="ok" if outcome[0] else "fehlgeschlagen",
            )
            return check_page(ctx, request, session, probe=outcome)

        return await run_in_threadpool(handle)

    return router
