"""Tickets: Auswahl in der Hierarchie (Startseite) und „Neu lesen“."""

from __future__ import annotations

from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from ...integrations.azuredevops.client import AzureDevOpsError
from ...repository import Session
from ...tasklinks import AFTER_FORM_CHOICES
from ...ui.kit import SessionDep, can_write, posted
from ..epics import EpicChoice
from ..formtemplates import grouped
from ..tree import MAX_DEPTH, Level, Node, levels, parse_item
from .common import PREFIX, _int, owner_of
from .context import TicketsContext, chosen_from


def existing_tasks(ctx: TicketsContext, parent: Node) -> tuple[list[Node], str]:
    """Was schon unter dem gewählten Element hängt, frisch gelesen (hilft gegen Doppelte)."""
    if ctx.client is None or not parent.child_ids:
        return [], ""
    try:
        items = ctx.client.work_items(list(parent.child_ids)[:200])
    except AzureDevOpsError as exc:
        return [], str(exc)
    nodes = [node for node in map(parse_item, items) if node is not None]
    return sorted(nodes, key=lambda node: node.id, reverse=True), ""


def index_page(
    ctx: TicketsContext,
    request: Request,
    session: Session,
    chosen: list[int | None],
    *,
    status_code: int = 200,
    task_raw: str = "",
    **context: object,
) -> Response:
    """Startseite: Auswahl, Tickets unter dem gewählten Element und das Formular."""
    config = ctx.config
    tree, tree_error = ctx.tree_or_error()
    choice: EpicChoice | None = None
    if tree is not None:
        want_all = request.query_params.get("all") == "1"
        choice = ctx.epic_choice(session, tree, chosen, want_all=want_all)
        tree = choice.tree
    found: list[Level] = levels(tree, config, chosen) if tree is not None else []
    last = found[-1].selected if found else None
    parent = last if last is not None and config.is_parent(last.type) else None
    dead_end = last is not None and parent is None and len(found) <= MAX_DEPTH
    tasks, tasks_error = existing_tasks(ctx, parent) if parent is not None else ([], "")
    # Seit 4.7.0 nur ein eigener Eintrag (Admins jeder): Die Nummer steht in der Adresse.
    created = ctx.repository.order(
        _int(request.query_params.get("created")) or 0, owner=owner_of(session)
    )
    origin = ctx.origin_of(request, task_raw or request.query_params.get("task"))
    writable = can_write(request)
    # Seit 3.49.0: Erst die Tickets unter der Story, das Formular erst auf „Neues Ticket“.
    # Offen ist es auch nach einer abgelehnten Eingabe, mit einer Vorlage und aus
    # einer Aufgabe heraus.
    form_open = (
        parent is not None
        and writable
        and (request.query_params.get("new") == "1" or "entered" in context or origin is not None)
    )
    template_groups = (
        grouped(ctx.templates.all(), ctx.epics.member_teams(session.user.id)) if form_open else []
    )
    selection = {
        f"l{depth}": str(level.selected.id)
        for depth, level in enumerate(found)
        if level.selected is not None
    }
    return ctx.render(
        request,
        "index.html",
        session,
        status_code=status_code,
        tree=tree,
        tree_error=tree_error,
        levels=found,
        epics=choice,
        parent=parent,
        dead_end=dead_end,
        tasks=tasks,
        tasks_error=tasks_error,
        tenant_names=ctx.tenants() if ctx.tenants is not None else [],
        people=ctx.people() if ctx.people is not None else [],
        tenant_required=config.tenant_required,
        due_enabled=bool(ctx.due_field),
        due_required=ctx.due_required(parent.project) if parent is not None else False,
        task_type=ctx.task_type(),
        created=created,
        origin=origin,
        after_choices=AFTER_FORM_CHOICES,
        writable=writable,
        form_open=form_open,
        template_groups=template_groups,
        close_url=f"{PREFIX}/?{urlencode(selection)}",
        **context,
    )


def create_router(ctx: TicketsContext) -> APIRouter:
    router = APIRouter()

    @router.get("/", response_class=HTMLResponse)
    def index(request: Request, session: SessionDep) -> Response:
        return index_page(ctx, request, session, chosen_from(request.query_params.get))

    @router.post("/reload")
    async def reload(request: Request, session: SessionDep) -> Response:
        """Liest die Hierarchie sofort neu; die Auswahl bleibt."""
        names = [f"l{depth}" for depth in range(MAX_DEPTH + 1)]
        values = await posted(request, session, *names, "task", "all", max_fields=MAX_DEPTH + 6)
        if ctx.cache is not None:
            ctx.cache.drop()
        ctx.due_known.clear()
        query = {name: values[name] for name in names if _int(values[name]) is not None}
        if _int(values["task"]) is not None:
            query["task"] = values["task"]
        if values["all"] == "1":
            query["all"] = "1"
        return RedirectResponse(
            f"{PREFIX}/?{urlencode({**query, 'msg': 'reloaded'})}", status_code=303
        )

    return router
