"""Tickets: Seite „Spezialfunktionen“ (seit 4.2.0): JSON-Import und Aufgaben zu einer User Story."""

from __future__ import annotations

import threading
from datetime import date
from functools import partial
from pathlib import PurePath
from typing import NoReturn
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException

from ...audit import note as audit_note
from ...dates import DAY_ERROR, parse_day
from ...devopstickets import TicketNotCreated, personal_client, request_log, send
from ...integrations.azuredevops.client import AzureDevOpsError
from ...integrations.azuredevops.config import AzureDevOpsConfig, parse_work_item_id
from ...repository import Session
from ...security import tokens_equal
from ...ui.kit import SessionDep, form_str, posted, require_write
from ..config import MAX_STORY_TASKS
from ..fields import known_fields
from ..form import MAX_TENANTS, FormError, assignee, chosen_tenants
from ..importfields import (
    ImportField,
    chosen,
    requires,
    suggest_type,
    type_details,
    unknown_types,
    wanted,
)
from ..importfile import MAX_FILE_BYTES, ImportFileError, read_import, type_counts
from ..imports import (
    DRAFT,
    RUNNING,
    STOPPED,
    STOPPING,
    Importer,
    ImportItem,
    ImportRepository,
    TicketImport,
    already_there,
    children_of,
)
from ..story import plan, read_story
from ..tree import TicketClient, parse_item
from .common import PREFIX, _int, logger, owner_of
from .context import TicketsContext

MAX_TYPES = 50
"""So viele Typen nimmt die Zuordnung höchstens an."""

SKIPPED = {
    "due": "Fälligkeit",
    "tenant": "Mandant",
    "points": "Story Points",
    "priority": "Priorität",
}
"""Schlüssel in der Adresse der Bestätigung; angezeigt wird nur, was hier steht."""


def _not_found() -> NoReturn:
    raise StarletteHTTPException(status_code=404)


def create_router(ctx: TicketsContext, imports: ImportRepository, importer: Importer) -> APIRouter:
    router = APIRouter()
    story_lock = threading.Lock()

    def access(session: Session) -> tuple[TicketClient, AzureDevOpsConfig]:
        client = ctx.client_of(session)
        if client is None or ctx.devops is None:
            raise FormError("Azure DevOps ist nicht eingerichtet (Verwaltung → Anbindungen).")
        return client, ctx.devops

    def writer(session: Session) -> tuple[TicketClient, AzureDevOpsConfig]:
        """Zum Anlegen: nur mit dem eigenen Zugriffstoken der Person (``access`` liest). Ohne
        eines ``TicketNotCreated`` mit dem Statuscode der Antwort: 403 wie im Formular (bis
        4.11.0 hier 400), 502 bei einem nicht lesbaren Token."""
        client = personal_client(lambda: ctx.writer_of(session))
        if client is None or ctx.devops is None:
            raise FormError("Azure DevOps ist nicht eingerichtet (Verwaltung → Anbindungen).")
        return client, ctx.devops

    def note(request: Request, session: Session, action: str, target: str) -> None:
        audit_note(request, ctx.audit, session.user.username, action, target=target)

    def page(
        request: Request,
        session: Session,
        *,
        status_code: int = 200,
        error: FormError | None = None,
        story: str = "",
    ) -> Response:
        names = ctx.config.story_tasks
        parts = request.query_params.get("created", "").split(",")[:MAX_STORY_TASKS]
        numbers = [_int(part) for part in parts]
        owner = owner_of(session)
        created = [
            order
            for n in numbers
            if n and (order := ctx.repository.order(n, owner=owner)) is not None
        ]
        skipped = request.query_params.get("skipped", "").split(",")
        return ctx.render(
            request,
            "special.html",
            session,
            status_code=status_code,
            error=error,
            story=story or request.query_params.get("story", "")[:12],
            created=created,
            existing=min(_int(request.query_params.get("existing")) or 0, len(names)),
            story_tasks=names,
            skipped=[SKIPPED[key] for key in skipped if key in SKIPPED],
            imports=imports.recent(session.user.id),
        )

    @router.get("/special", response_class=HTMLResponse)
    def special(request: Request, session: SessionDep) -> Response:
        require_write(request)
        return page(request, session)

    # --- Aufgaben zu einer User Story ------------------------------------------------------------

    @router.post("/special/story", response_class=HTMLResponse)
    async def story_tasks(request: Request, session: SessionDep) -> Response:
        """Die eingestellten Aufgaben. Gibt es eine davon schon, bleibt sie, wie sie ist: Ein
        zweiter Klick und ein Versuch nach einem Fehler legen nur an, was noch fehlt."""
        require_write(request)
        raw = (await posted(request, session, "story"))["story"]

        def handle() -> Response:
            created: list[int] = []
            try:
                client, devops = writer(session)
            except TicketNotCreated as exc:
                error = FormError(f"Nichts angelegt. {exc}.")
                return page(request, session, status_code=exc.status, error=error, story=raw[:12])
            except FormError as exc:
                return page(request, session, status_code=400, error=exc, story=raw[:12])
            try:
                try:
                    number = parse_work_item_id(raw, "User Story")
                except ValueError as exc:
                    raise FormError(f"{exc}.", "story") from None
                if number is None:
                    raise FormError("Bitte die Nummer der User Story angeben.", "story")
                with story_lock:
                    existing, skipped = create_tasks(
                        request, session, client, devops, number, created
                    )
            except (FormError, AzureDevOpsError) as exc:
                error = exc if isinstance(exc, FormError) else FormError(str(exc), "story")
                if created:
                    error = FormError(
                        f"Angelegt: {len(created)} von {len(ctx.config.story_tasks)} Aufgaben, dann"
                        f" kam ein Fehler: {error.message}. Ein neuer Versuch legt nur die"
                        " fehlenden an.",
                        "story",
                    )
                status = 400 if isinstance(exc, FormError) else 502
                return page(request, session, status_code=status, error=error, story=raw[:12])
            query = {
                "story": str(number),
                "created": ",".join(map(str, created)),
                "existing": str(existing),
                "skipped": ",".join(key for key, name in SKIPPED.items() if name in skipped),
            }
            return RedirectResponse(f"{PREFIX}/special?{urlencode(query)}", status_code=303)

        return await run_in_threadpool(handle)

    def create_tasks(
        request: Request,
        session: Session,
        client: TicketClient,
        devops: AzureDevOpsConfig,
        number: int,
        created: list[int],
    ) -> tuple[int, tuple[str, ...]]:
        """(schon vorhandene Aufgaben, nicht übernommene Angaben); ``created`` füllt sich dabei,
        damit nach einem Fehler feststeht, was es schon gibt."""
        found = client.work_items([number])
        item, story = read_story(found, number, ctx.config)
        known = known_fields(client, story.project, ctx.task_type())
        tenants = ctx.tenants() if ctx.tenants is not None else []
        wanted = plan(item, story, ctx.config, devops, known, tenants)
        present = {node.title.casefold() for node in children_of(client, story.id)}
        existing = 0
        # Der gemeinsame Ablauf (``devopstickets``): je Aufgabe ein Eintrag im Änderungsprotokoll
        # mit Nummer oder Grund, unter derselben Aktion wie im Formular.
        log = request_log(
            request, ctx.audit, session.user.username, "Aufgabe in Azure DevOps anlegen"
        )
        for draft in wanted.drafts:
            if draft.title.casefold() in present:
                existing += 1
                continue
            try:
                task = send(
                    log,
                    f"unter #{story.id}: {draft.title[:60]}",
                    partial(client.create, draft),
                    created=f"unter #{story.id}: {draft.title}",
                )
            except TicketNotCreated as exc:
                logger.warning("Aufgabe zu Story %s nicht angelegt: %s", story.id, exc)
                raise
            created.append(
                ctx.repository.record(
                    username=session.user.username,
                    work_item_id=task,
                    project=draft.project,
                    parent_id=story.id,
                    path=story.label,
                    title=draft.title,
                    tenants=draft.tags,
                    assigned_to=draft.assigned_to or "",
                )
            )
        if created:
            note(
                request,
                session,
                "Aufgaben zu User Story anlegen",
                f"{len(created)} unter #{story.id}: {story.title[:120]}",
            )
        return existing, wanted.skipped

    # --- Import aus einer JSON-Datei -------------------------------------------------------------

    @router.post("/special/import", response_class=HTMLResponse)
    async def import_upload(request: Request, session: SessionDep) -> Response:
        """Liest die Datei und zeigt die Vorschau; in Azure DevOps entsteht noch nichts."""
        require_write(request)
        raw, name = b"", ""
        async with request.form(max_files=1, max_fields=4) as form:
            if not tokens_equal(form_str(form.get("csrf_token")), session.csrf_token):
                raise StarletteHTTPException(status_code=403)
            upload = form.get("file")
            if isinstance(upload, UploadFile) and upload.filename:
                raw = await upload.read(MAX_FILE_BYTES + 1)
                name = PurePath(upload.filename).name

        def handle() -> Response:
            try:
                if not raw:
                    raise FormError("Bitte eine JSON-Datei wählen.", "file")
                if len(raw) > MAX_FILE_BYTES:
                    raise FormError("Die Datei ist größer als 2 MB.", "file")
                try:
                    source = read_import(raw)
                except ImportFileError as exc:
                    raise FormError(str(exc), "file") from None
                client, _ = access(session)
                nodes = [parse_item(entry) for entry in client.work_items([source.parent_id])]
                parent = nodes[0] if nodes else None
                if parent is None:
                    raise FormError(
                        f"Das Element #{source.parent_id} aus „parent“ gibt es nicht, oder dein"
                        " Zugang sieht es nicht.",
                        "file",
                    )
            except AzureDevOpsError as exc:
                return page(request, session, status_code=502, error=FormError(str(exc), "file"))
            except FormError as exc:
                return page(request, session, status_code=400, error=exc)
            user = session.user
            number = imports.add(source, parent, name[:200], user.id, user.username)
            query = (
                f"?{urlencode({'ignored': ', '.join(source.ignored)})}" if source.ignored else ""
            )
            return RedirectResponse(f"{PREFIX}/special/import/{number}{query}", status_code=303)

        return await run_in_threadpool(handle)

    def load(import_id: int, session: Session, *, own: bool = False) -> TicketImport:
        """Eine Vorschau und die Knöpfe gehören dem, der hochgeladen hat: Der Import läuft unter
        dessen Zugang zu Azure DevOps."""
        job = imports.get(import_id)
        if job is None or ((own or job.state == DRAFT) and job.user_id != session.user.id):
            _not_found()
        return job

    def asked(
        session: Session, job: TicketImport, items: list[ImportItem]
    ) -> tuple[list[ImportField], list[str]]:
        """Felder, die die Vorschau abfragt, und die Typen, die eine Fälligkeit verlangen."""
        client, devops = access(session)
        types = [kind for kind, _ in type_counts([item.type for item in items])]
        if unknown_types(types, client.work_item_types(job.project)):
            raise FormError("Bitte zuerst die Typen zuordnen.")
        details = type_details(client, job.project, types)
        found = client.work_items([job.parent_id])
        above = found[0].get("fields") if found else None
        fields = wanted(details, devops, above if isinstance(above, dict) else {})
        return fields, requires(details, ctx.due_field) if ctx.due_field else []

    def import_page(
        request: Request,
        session: Session,
        job: TicketImport,
        *,
        status_code: int = 200,
        error: FormError | None = None,
        entered: dict[str, str] | None = None,
        picked: list[str] | None = None,
    ) -> Response:
        items = imports.items(job.id)
        doubles: list[str] = []
        fields: list[ImportField] = []
        due_types: list[str] = []
        retype: list[tuple[str, int, str]] = []
        available: list[str] = []
        if job.state == DRAFT:
            try:
                client, _ = access(session)
                doubles = already_there(client, job.parent_id, items)
                available = client.work_item_types(job.project)
                counts = type_counts([item.type for item in items])
                missing = unknown_types([kind for kind, _ in counts], available)
                retype = [
                    (kind, number, suggest_type(kind, available, ctx.task_type()))
                    for kind, number in counts
                    if kind in missing
                ]
                if not retype:
                    fields, due_types = asked(session, job, items)
            except AzureDevOpsError as exc:
                error = error or FormError(str(exc))
            except FormError as exc:
                error = error or exc
        return ctx.render(
            request,
            "import.html",
            session,
            status_code=status_code,
            job=job,
            items=items,
            counts=type_counts([item.type for item in items]),
            doubles=doubles,
            own=job.user_id == session.user.id,
            ignored=request.query_params.get("ignored", "")[:300],
            error=error,
            entered=entered or {},
            picked=picked or [],
            tenant_names=ctx.tenants() if ctx.tenants is not None else [],
            people=ctx.people() if ctx.people is not None else [],
            due_enabled=bool(ctx.due_field),
            due_types=due_types,
            fields=fields,
            retype=retype,
            available=available,
        )

    @router.get("/special/import/{import_id}", response_class=HTMLResponse)
    def import_view(request: Request, import_id: int, session: SessionDep) -> Response:
        require_write(request)
        return import_page(request, session, load(import_id, session))

    def configure(
        session: Session, job: TicketImport, values: dict[str, str], picked: list[str]
    ) -> None:
        """Mandant, Person, Fälligkeit und verlangte Felder für die Elemente der Vorschau."""
        tags = chosen_tenants(ctx.tenants() if ctx.tenants is not None else [], picked)
        person = assignee(values["assigned_to"], ctx.people() if ctx.people is not None else [])
        due: date | None = None
        if values["due"].strip() and ctx.due_field:
            try:
                due = parse_day(values["due"])
            except ValueError:
                raise FormError(f"Fälligkeit: {DAY_ERROR}.", "due") from None
        fields, due_types = asked(session, job, imports.items(job.id))
        if due is None and due_types:
            raise FormError(
                f"Bitte die Fälligkeit angeben; Azure DevOps verlangt sie an"
                f" {', '.join(due_types)}.",
                "due",
            )
        imports.configure(
            job.id, tuple(tags), person, due, chosen(fields, values, tags, access(session)[1])
        )

    @router.post("/special/import/{import_id}/types", response_class=HTMLResponse)
    async def import_types(request: Request, import_id: int, session: SessionDep) -> Response:
        """Ordnet Typen der Datei, die das Projekt nicht kennt, einem vorhandenen Typ zu (seit
        4.5.0). Die Elemente der Vorschau tragen danach den gewählten Typ."""
        require_write(request)
        async with request.form(max_files=0, max_fields=2 * MAX_TYPES + 3) as form:
            if not tokens_equal(form_str(form.get("csrf_token")), session.csrf_token):
                raise StarletteHTTPException(status_code=403)
            old = [form_str(value) for value in form.getlist("from")]
            new = [form_str(value) for value in form.getlist("to")]

        def handle() -> Response:
            job = load(import_id, session, own=True)
            if job.state != DRAFT:
                return RedirectResponse(f"{PREFIX}/special/import/{job.id}", status_code=303)
            client, _ = access(session)
            available = client.work_item_types(job.project)
            names = {name.casefold(): name for name in available}
            present = {item.type for item in imports.items(job.id)}
            if len(old) != len(new) or not set(old) <= present:
                raise StarletteHTTPException(status_code=400)
            if not all(names.get(kind.casefold()) for kind in new):
                return import_page(
                    request,
                    session,
                    job,
                    status_code=400,
                    error=FormError("Bitte für jeden Typ einen Typ aus dem Projekt wählen."),
                )
            changes = {
                kind: names[target.casefold()]
                for kind, target in zip(old, new, strict=True)
                if kind != names[target.casefold()]
            }
            if changes and imports.retype(job.id, changes):
                text = ", ".join(f"{kind} → {target}" for kind, target in changes.items())
                note(request, session, "Ticket-Import: Typen zuordnen", text[:300])
            return RedirectResponse(f"{PREFIX}/special/import/{job.id}", status_code=303)

        return await run_in_threadpool(handle)

    @router.post("/special/import/{import_id}/start", response_class=HTMLResponse)
    async def import_start(request: Request, import_id: int, session: SessionDep) -> Response:
        """Prüft je Typ ein Element in Azure DevOps (ohne es zu speichern) und startet dann."""
        require_write(request)
        async with request.form(max_files=0, max_fields=MAX_TENANTS + 60) as form:
            if not tokens_equal(form_str(form.get("csrf_token")), session.csrf_token):
                raise StarletteHTTPException(status_code=403)
            values = {name: form_str(form.get(name)) for name in ("assigned_to", "due")}
            values |= {name: form_str(form.get(name)) for name in form if name.startswith("field-")}
            picked = [form_str(value) for value in form.getlist("tenants")]

        def handle() -> Response:
            job = load(import_id, session, own=True)
            back = RedirectResponse(f"{PREFIX}/special/import/{job.id}", status_code=303)
            if job.state not in (DRAFT, STOPPED):
                return back
            first = job.state == DRAFT
            try:
                client, _ = writer(session)
                if first:
                    configure(session, job, values, picked)
                    job = load(import_id, session, own=True)
                    importer.check(job, imports.items(job.id), client)
            except (AzureDevOpsError, FormError) as exc:
                # Ohne eigenes Zugriffstoken 403 (bis 4.11.0: 400), sonst 502.
                status = exc.status if isinstance(exc, TicketNotCreated) else 502
                return import_page(
                    request,
                    session,
                    job,
                    status_code=400 if isinstance(exc, FormError) else status,
                    error=exc
                    if isinstance(exc, FormError)
                    else FormError(f"Nichts angelegt. {exc}"),
                    entered=values,
                    picked=picked,
                )
            if importer.start(job.id, client):
                note(
                    request,
                    session,
                    "Ticket-Import starten" if first else "Ticket-Import fortsetzen",
                    f"{job.total - job.done} Elemente unter #{job.parent_id} ({job.file_name})",
                )
            return back

        return await run_in_threadpool(handle)

    @router.post("/special/import/{import_id}/stop")
    async def import_stop(request: Request, import_id: int, session: SessionDep) -> Response:
        require_write(request)
        await posted(request, session)

        def handle() -> Response:
            job = load(import_id, session, own=True)
            if imports.move(job.id, (RUNNING,), STOPPING):
                note(request, session, "Ticket-Import anhalten", f"unter #{job.parent_id}")
            return RedirectResponse(f"{PREFIX}/special/import/{job.id}", status_code=303)

        return await run_in_threadpool(handle)

    @router.post("/special/import/{import_id}/discard")
    async def import_discard(request: Request, import_id: int, session: SessionDep) -> Response:
        """Verwirft eine Vorschau; in Azure DevOps gibt es dazu noch nichts."""
        require_write(request)
        await posted(request, session)

        def handle() -> Response:
            job = load(import_id, session, own=True)
            if imports.discard(job.id):
                note(request, session, "Ticket-Import verwerfen", job.file_name)
            return RedirectResponse(f"{PREFIX}/special?msg=import_discarded", status_code=303)

        return await run_in_threadpool(handle)

    return router
