"""Server / Systeme: Abhängigkeiten zwischen Diensten pflegen und als Baum zeigen (seit 3.62.0).

Je Dienst eines Servers lässt sich eintragen, welche anderen Dienste er braucht, auf demselben
oder einem anderen Server aus dem Portal. Das gilt für jeden Server mit gemeldeten Diensten und
hängt nicht am automatischen Start; der nutzt die Liste als Voraussetzungen, wenn er eingestellt
ist (``systems/autostart.py``). Die Seite „Abhängigkeiten“ zeigt alles Gepflegte als Baum: je
Dienst, was er braucht und wer ihn braucht.
"""

from __future__ import annotations

from collections.abc import Callable

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from ... import edits, fielderrors
from ...config import SAP_APP
from ...hostnames import short_name
from ...repository import Session
from ...saphosts import SapHost
from ...ui.kit import SessionDep, posted, require_write, sees
from ..autostart import MAX_REQUIREMENTS, AutoStarter, RequirementError
from ..control import MAX_SERVICE_NAME
from ..dependencies import Branch, DependencyReader, Node
from ..models import Service, SystemRecord
from .common import PREFIX
from .context import SystemsContext

STATUS_TITLES = {
    "Running": "läuft",
    "Stopped": "gestoppt",
    "Inactive": "inaktiv",
    "Failed": "fehlgeschlagen",
    "": "nicht gemeldet",
}


TITLES = {"requires": "Abhängigkeiten"}


def create_router(
    ctx: SystemsContext,
    autostart: AutoStarter,
    reader: DependencyReader,
    *,
    sap_links: Callable[[], list[SapHost]] | None = None,
) -> APIRouter:
    router = APIRouter()
    repository = ctx.repository
    render = ctx.render
    note = ctx.note

    def service_of(system: SystemRecord, name: str) -> Service:
        """Nur Dienste, die der Server gemeldet hat."""
        wanted = name[:MAX_SERVICE_NAME]
        for service in repository.services(system.id):
            if service.name == wanted:
                return service
        raise StarletteHTTPException(status_code=404)

    def named_server(name: str) -> tuple[SystemRecord | None, str]:
        """Server mit diesem Namen; ein Kurzname genügt, wenn er eindeutig ist."""
        exact = repository.find_by_name(name) if name else None
        if exact is not None:
            return exact, ""
        short = short_name(name) if name else ""
        found = [item for item in repository.list_systems() if short_name(item.name) == short]
        if len(found) == 1:
            return found[0], ""
        if found:
            return None, f"„{name[:80]}“ ist mehrdeutig. Bitte den vollständigen Namen angeben."
        return None, f"„{name[:80]}“ ist kein Server im Portal."

    def required_services(
        system: SystemRecord, service: Service, raw: str
    ) -> tuple[list[tuple[int, str]], str]:
        """Eingabe der Abhängigkeiten: je Zeile ``Dienst`` (derselbe Server) oder
        ``Server/Dienst``. Nur Server aus dem Portal und Dienste, die sie gemeldet haben."""
        lines = [line.strip() for line in raw.splitlines() if line.strip()]
        if len(lines) > MAX_REQUIREMENTS:
            return [], f"Bitte höchstens {MAX_REQUIREMENTS} Abhängigkeiten angeben."
        found: list[tuple[int, str]] = []
        for line in lines:
            server, separator, wanted = line.replace(chr(92), "/").partition("/")
            target: SystemRecord | None = system
            if separator:
                target, problem = named_server(server.strip())
                if target is None:
                    return [], problem
            else:
                wanted = line
            shown = wanted.strip()[:80]
            wanted = wanted.strip().casefold()
            match = next(
                (
                    item
                    for item in repository.services(target.id)
                    if wanted in (item.name.casefold(), item.display_name.casefold())
                ),
                None,
            )
            if match is None:
                return [], f"{target.name} hat keinen Dienst „{shown}“ gemeldet."
            if target.id == system.id and match.name == service.name:
                return [], "Ein Dienst kann nicht von sich selbst abhängen."
            found.append((target.id, match.name))
        return found, ""

    @router.get("/systems/{system_id}/services/requirements")
    def requirement_suggestions(
        request: Request, system_id: int, session: SessionDep, name: str = "", q: str = ""
    ) -> JSONResponse:
        """Vorschläge für das Feld „Abhängigkeiten“: gemeldete Dienste aus dem Inventar."""
        require_write(request)
        system = ctx.load(system_id)
        service = service_of(system, name)
        return JSONResponse(
            [
                {
                    "value": item.entry(system.id),
                    "label": (
                        (item.display_name or item.name)
                        + (
                            f" ({item.name})"
                            if item.display_name
                            and item.name.casefold() not in item.display_name.casefold()
                            else ""
                        )
                        + (
                            " · dieser Server"
                            if item.system_id == system.id
                            else f" · {item.server}"
                        )
                        + " · "
                        + (STATUS_TITLES.get(item.status, item.status) or "Zustand nicht gemeldet")
                    ),
                }
                for item in autostart.store.suggest(system.id, service.name, q)
            ],
            headers={"Cache-Control": "no-store"},
        )

    def form_values(system: SystemRecord, service: Service) -> dict[str, str]:
        """Die gepflegten Abhängigkeiten, wie das Formular sie zeigt: je Zeile eine."""
        current = autostart.store.requirements_for(system.id).get(service.name, ())
        return {"requires": "\n".join(item.entry(system.id) for item in current)}

    def form_page(
        request: Request,
        session: Session,
        system: SystemRecord,
        service: Service,
        values: dict[str, str],
        error: fielderrors.FormError | None = None,
    ) -> Response:
        current = autostart.store.requirements_for(system.id).get(service.name, ())
        graph = reader.graph()
        users = [graph.nodes[key] for key in graph.needed_by.get((system.id, service.name), [])]
        return render(
            request,
            "dependencies_form.html",
            session,
            system=system,
            service=service,
            current=current,
            users=sorted(users, key=lambda node: (node.server.casefold(), node.name.casefold())),
            values=values,
            auto=autostart.store.for_system(system.id).get(service.name),
            max_requirements=MAX_REQUIREMENTS,
            status_titles=STATUS_TITLES,
            error=error,
            titles=TITLES,
            status_code=error.status_code if error else 200,
        )

    @router.get("/systems/{system_id}/services/dependencies", response_class=HTMLResponse)
    def dependencies_form(
        request: Request, system_id: int, session: SessionDep, name: str = ""
    ) -> Response:
        require_write(request)
        system = ctx.load(system_id)
        service = service_of(system, name)
        return form_page(
            request, session, system, service, edits.marked(form_values(system, service))
        )

    @router.post("/systems/{system_id}/services/dependencies", response_class=HTMLResponse)
    async def dependencies_save(request: Request, system_id: int, session: SessionDep) -> Response:
        require_write(request)
        fields = await posted(request, session, "name", "requires", edits.SEEN)

        def handle() -> Response:
            system = ctx.load(system_id)
            service = service_of(system, fields["name"])
            raw = fields["requires"][:4000]
            sent = {"requires": raw, edits.SEEN: fields[edits.SEEN]}

            def again(message: str) -> Response:
                error = fielderrors.FormError({"requires": message})
                return form_page(request, session, system, service, sent, error)

            required, problem = required_services(system, service, raw)
            if problem:
                return again(problem)
            try:
                with edits.guard(
                    repository.database,
                    f"systems/dependencies/{system.id}/{service.name}",
                    lambda: form_values(system, service),
                    sent,
                    TITLES,
                    session,
                ):
                    autostart.store.set_requirements(system.id, service.name, required)
            except edits.EditConflictError as exc:
                return form_page(request, session, system, service, exc.values, exc)
            except RequirementError as exc:
                return again(str(exc))
            saved = autostart.store.requirements_for(system.id).get(service.name, ())
            note(
                request,
                session,
                "Abhängigkeiten eines Dienstes ändern",
                f"{system.name}: {service.name}: "
                + (", ".join(item.title(system.id) for item in saved) or "keine"),
            )
            return RedirectResponse(
                f"{PREFIX}/systems/{system.id}?msg=dependencies_saved#services", status_code=303
            )

        return await run_in_threadpool(handle)

    @router.get("/dependencies", response_class=HTMLResponse)
    def dependency_tree(
        request: Request, session: SessionDep, system: str = "", name: str = ""
    ) -> Response:
        """Alles Gepflegte als Baum; mit Server und Dienst der Baum eines Dienstes in beide
        Richtungen, nur mit Server die Bäume, in denen der Server vorkommt."""
        graph = reader.graph()
        system_id = int(system) if system.isascii() and system.isdigit() and len(system) < 10 else 0
        focus: Node | None = None
        down: Branch | None = None
        up: Branch | None = None
        trees: list[Branch] = []
        if system_id and name:
            record = ctx.load(system_id)
            service = service_of(record, name)
            key = (record.id, service.name)
            focus = graph.nodes.get(key) or Node(
                record.id, record.name, service.name, service.display_name, service.status
            )
            down, up = graph.tree(key), graph.tree(key, up=True)
        else:
            trees = [tree for tree in map(graph.tree, graph.roots()) if tree is not None]
            if system_id:
                trees = [
                    tree for tree in trees if any(key[0] == system_id for key in tree.all_keys())
                ]
        # Wie in der Server-Akte: nur, wer die Anwendung SAP sehen darf.
        sap_shown = sap_links is not None and sees(request, SAP_APP)
        sap = sap_links() if sap_links is not None and sap_shown and focus is None else []
        if system_id:
            sap = [item for item in sap if item.system_id == system_id]
        return render(
            request,
            "dependencies.html",
            session,
            focus=focus,
            down=down,
            up=up,
            trees=trees,
            total=sum(len(items) for items in graph.needs.values()),
            servers=graph.servers(),
            system_id=system_id,
            status_titles=STATUS_TITLES,
            sap=sap,
            sap_enabled=sap_shown,
        )

    return router
