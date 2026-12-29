"""„Punkte kopieren“: Auswahl, Vorschau und Kopie auf andere Systeme derselben Checkliste."""

from __future__ import annotations

from dataclasses import dataclass, field

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from ...repository import Session
from ...security import tokens_equal
from ...ui.kit import SessionDep, form_str, recorded, require_write
from ..copying import Plan
from ..models import NO_SYSTEM
from .common import known_list, known_system, list_url, system_title
from .context import WebContext

MAX_ITEMS = 1000
MAX_TARGETS = 500


@dataclass(frozen=True)
class Choice:
    """Was im Formular steht; ``items`` None heißt: noch nicht gewählt, alle angekreuzt."""

    items: frozenset[str] | None = None
    targets: frozenset[str] = field(default_factory=frozenset)
    tenants: bool = False


def _audited(name: str, source: str, plans: list[Plan]) -> str:
    parts = []
    for plan in plans:
        text = f"{plan.system}: {len(plan.new)} kopiert"
        if plan.skipped:
            text += f", übersprungen: {', '.join(plan.skipped)}"
        parts.append(text)
    target = f"{name}, von {source}; {'; '.join(parts)}"
    return target if len(target) <= 500 else target[:499] + "…"


def create_router(ctx: WebContext) -> APIRouter:
    repository = ctx.repository
    router = APIRouter()

    def targets_for(checklist: str, source: str) -> list[str]:
        """Systeme, die in dieser Checkliste neue Punkte annehmen, ohne die Quelle."""
        assigned = repository.assignments()
        return [
            name
            for name in ctx.system_choices()
            if name.casefold() != source.casefold()
            and assigned.get(name.casefold(), checklist) == checklist
        ][:MAX_TARGETS]

    def show(
        request: Request,
        session: Session,
        checklist: str,
        source: str,
        choice: Choice,
        error: str = "",
        plans: list[Plan] | None = None,
    ) -> Response:
        return ctx.render(
            request,
            "copy.html",
            session,
            checklist=checklist,
            system=source,
            items=repository.items(checklist, source)[:MAX_ITEMS],
            targets=targets_for(checklist, source),
            choice=choice,
            error=error,
            plans=plans,
            people={person.id: person.label for person in repository.people()},
            status_code=400 if error else 200,
        )

    @router.get("/copy", response_class=HTMLResponse)
    def page(request: Request, session: SessionDep) -> Response:
        require_write(request)
        checklist = known_list(request.query_params.get("list", ""), repository.lists())
        source = known_system(request.query_params.get("system", ""), ctx.system_choices())
        if not source or not checklist:
            return RedirectResponse(list_url(checklist), status_code=303)
        return show(request, session, checklist, source, Choice())

    @router.post("/copy", response_class=HTMLResponse)
    async def run(request: Request, session: SessionDep) -> Response:
        require_write(request)
        async with request.form(max_files=0, max_fields=MAX_ITEMS + MAX_TARGETS + 6) as form:
            if not tokens_equal(form_str(form.get("csrf_token")), session.csrf_token):
                raise StarletteHTTPException(status_code=403)
            checklist = form_str(form.get("list"))
            raw_source = form_str(form.get("system"))
            step = form_str(form.get("step"))
            choice = Choice(
                items=frozenset(form_str(value) for value in form.getlist("item")),
                targets=frozenset(form_str(value) for value in form.getlist("target")),
                tenants=form_str(form.get("tenants")) == "1",
            )

        def handle() -> Response:
            lists = repository.lists()
            source = known_system(raw_source, ctx.system_choices())
            if checklist not in lists or not source:
                raise StarletteHTTPException(status_code=400)
            wanted = choice.items or frozenset()
            items = [i for i in repository.items(checklist, source) if str(i.id) in wanted]
            targets = [name for name in targets_for(checklist, source) if name in choice.targets]
            # Was es nicht (mehr) gibt oder der Benutzer nicht sieht, ist ein Fehler: Sonst fehlte
            # es am Ziel, ohne dass es jemand merkt.
            if len(items) != len(wanted) or len(targets) != len(choice.targets):
                raise StarletteHTTPException(status_code=400)
            missing = "Bitte mindestens ein Zielsystem wählen." if not targets else ""
            missing = missing or ("Bitte mindestens einen Punkt wählen." if not items else "")
            if missing or step == "choose":
                return show(request, session, checklist, source, choice, missing)
            plans = repository.copy_plans(items, targets, tenants=choice.tenants)
            if step != "copy":
                return show(request, session, checklist, source, choice, plans=plans)
            if not any(plan.new for plan in plans):
                return RedirectResponse(list_url(checklist, source, msg="copied_none"), 303)
            name = system_title(source) if source == NO_SYSTEM else source
            target = _audited(lists[checklist], name, plans)
            with recorded(ctx.note, request, session, "SAP-Package-Punkte kopieren", target):
                repository.copy(items, targets, tenants=choice.tenants)
            after = targets[0] if len(targets) == 1 else source
            return RedirectResponse(list_url(checklist, after, msg="copied"), status_code=303)

        return await run_in_threadpool(handle)

    return router
