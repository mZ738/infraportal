"""Tickets: Aufgabe in Azure DevOps anlegen und die Seite „Angelegt“."""

from __future__ import annotations

from datetime import date
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException

from ...config import TASKS_APP
from ...dates import DAY_ERROR, parse_day
from ...devopstickets import TicketNotCreated, personal_client, request_log, send
from ...integrations.azuredevops.client import (
    MAX_TITLE_LENGTH,
    AzureDevOpsError,
    WorkItemDraft,
)
from ...repository import Session
from ...security import tokens_equal
from ...ui.kit import SessionDep, form_str, require_write
from ..form import (
    MAX_DESCRIPTION,
    MAX_TENANTS,
    FormError,
    assignee,
    chosen_tenants,
    description_html,
)
from ..images import FIELD as IMAGES_FIELD
from ..images import MAX_IMAGE_BYTES, MAX_IMAGES, RESELECT, attach, read_images
from ..tree import MAX_DEPTH, Node, Tree, levels
from .common import FETCH_HEADER, PREFIX, logger, owner_of
from .context import TicketsContext, chosen_from
from .tree import index_page


def read_draft(
    ctx: TicketsContext,
    values: dict[str, str],
    picked: list[str],
    tree: Tree | None,
    session: Session,
) -> tuple[WorkItemDraft, Node, str]:
    """Prüft die Eingabe und baut das Ticket; wirft ``FormError`` mit dem betroffenen Feld."""
    config, devops, tenants, people = ctx.config, ctx.devops, ctx.tenants, ctx.people
    if ctx.client is None or devops is None:
        raise FormError("Azure DevOps ist nicht eingerichtet (Verwaltung → Anbindungen).")
    if tree is None:
        raise FormError("Die Hierarchie ließ sich nicht aus Azure DevOps lesen.")
    chosen = chosen_from(values.get)
    # Mit denselben Epics wie die Auswahl: Wer eingeschränkt ist, legt unter fremden nichts an.
    found = levels(ctx.epic_choice(session, tree, chosen).tree, config, chosen)
    last = found[-1].selected if found else None
    if last is None or not config.is_parent(last.type):
        raise FormError(
            f"Bitte bis zu einem Element vom Typ {' oder '.join(config.parent_types)} wählen."
        )
    title = " ".join(values["title"].split())
    if not title:
        raise FormError("Bitte einen Titel angeben.", "title")
    if len(title) > MAX_TITLE_LENGTH:
        raise FormError(f"Der Titel hat höchstens {MAX_TITLE_LENGTH} Zeichen.", "title")
    text = values["description"].replace("\x00", "")
    if len(text) > MAX_DESCRIPTION:
        raise FormError(f"Die Beschreibung hat höchstens {MAX_DESCRIPTION} Zeichen.", "description")
    tags = chosen_tenants(
        tenants() if tenants is not None else [], picked, required=config.tenant_required
    )
    assigned = assignee(values["assigned_to"], people() if people is not None else [])
    due: date | None = None
    if values["due"].strip() and devops.due_date_field:
        try:
            due = parse_day(values["due"])  # seit 3.41.1 TT.MM.JJJJ, weiter auch ISO
        except ValueError:
            raise FormError(f"Fälligkeit: {DAY_ERROR}.", "due") from None
    if due is None and ctx.due_required(last.project):
        raise FormError(
            "Bitte die Fälligkeit angeben; Azure DevOps verlangt sie in diesem Projekt.", "due"
        )
    path = " > ".join(level.selected.label for level in found if level.selected)
    draft = WorkItemDraft(
        project=last.project,
        title=title,
        description_html=description_html(text),
        due_date=due,
        assigned_to=assigned or None,
        parent_id=last.id,
        tags=tuple(tags),
        area_path=last.area or None,
        iteration_path=last.iteration or None,
        work_item_type=config.task_type or None,
    )
    return draft, last, path


_MAX_FILE_PARTS = 4 * MAX_IMAGES
"""Mehr Dateien liest der Parser nicht (dann HTTP 400). Über ``MAX_IMAGES`` hinaus, damit ein
Bild zu viel als Fehler am Feld erscheint statt als nackte Fehlerseite."""


def create_router(ctx: TicketsContext) -> APIRouter:
    router = APIRouter()

    @router.post("/create")
    async def create(request: Request, session: SessionDep) -> Response:
        require_write(request)
        names = ["title", "description", "assigned_to", "due", "task", "checklist", "after"]
        names += [f"l{depth}" for depth in range(MAX_DEPTH + 1)]
        # Seit 4.6.0 mit Bildern (multipart); ohne Datei bleibt alles wie zuvor.
        async with request.form(
            max_files=_MAX_FILE_PARTS, max_fields=MAX_TENANTS + 40 + _MAX_FILE_PARTS
        ) as form:
            if not tokens_equal(form_str(form.get("csrf_token")), session.csrf_token):
                raise StarletteHTTPException(status_code=403)
            values = {name: form_str(form.get(name)) for name in names}
            picked = [form_str(value) for value in form.getlist("tenants")]
            # Ein Byte über der Grenze genügt, um „zu groß“ zu erkennen.
            files = [
                (item.filename or "", await item.read(MAX_IMAGE_BYTES + 1))
                for item in form.getlist(IMAGES_FIELD)
                if isinstance(item, UploadFile)
            ]
        by_script = request.headers.get(FETCH_HEADER) == "1"
        chosen = chosen_from(values.get)

        with_files = any(name or data for name, data in files)

        def failed(error: FormError, status_code: int) -> Response:
            # Ohne JavaScript lädt die Seite neu, und die Dateiauswahl ist leer.
            if with_files and not by_script:
                error = FormError(error.message + RESELECT, error.field)
            if by_script:
                return JSONResponse(
                    {"error": error.message, "field": error.field}, status_code=status_code
                )
            return index_page(
                ctx,
                request,
                session,
                chosen,
                status_code=status_code,
                error=error,
                entered=values,
                picked=picked,
                task_raw=values["task"],
            )

        def handle() -> Response:
            # Vor allem anderen: Eine Herkunft, die es für diesen Benutzer nicht gibt, legt
            # nichts an (404).
            origin = ctx.origin_of(request, values["task"])
            # Kein Ticket ohne eigenes Zugriffstoken: abgelehnt, bevor Azure DevOps gefragt wird
            # (403; 502, wenn das Token nicht lesbar ist). Der Ablauf ist der gemeinsame aller
            # Anwendungen (``devopstickets``).
            try:
                client = personal_client(lambda: ctx.writer_of(session))
            except TicketNotCreated as exc:
                return failed(FormError(f"Nichts angelegt. {exc}."), exc.status)
            tree, tree_error = ctx.tree_or_error()
            try:
                if tree_error:
                    raise FormError(tree_error)
                draft, parent, path = read_draft(ctx, values, picked, tree, session)
                images = read_images(files)
                if client is None:
                    raise FormError(
                        "Azure DevOps ist nicht eingerichtet (Verwaltung → Anbindungen)."
                    )
            except FormError as exc:
                return failed(exc, 400)
            # Seit 3.47.1 steht ein Fehlschlag mit dem Grund im Änderungsprotokoll (HTTP-Status
            # und Meldung von Azure DevOps, nie das Token): Sonst stand er nur einmal im Formular
            # dessen, der anlegen wollte. Der Titel ist gekürzt, damit der Grund in die 200
            # Zeichen des Protokolls passt.
            log = request_log(
                request, ctx.audit, session.user.username, "Aufgabe in Azure DevOps anlegen"
            )
            subject = f"unter #{parent.id}: {draft.title[:60]}"
            # Erst die Bilder, dann das Ticket (seit 4.6.0): Es nennt ihre Adressen. Scheitert
            # ein Bild, entsteht kein Ticket.
            if images:
                try:
                    draft = attach(draft, images, client.upload_attachment)
                except AzureDevOpsError as exc:
                    logger.warning(
                        "Aufgabe unter %s nicht angelegt (Bild nicht hochgeladen): %s",
                        parent.id,
                        exc,
                    )
                    log.failed(subject, f"Bild: {exc}")
                    return failed(
                        FormError(
                            f"Azure DevOps hat ein Bild nicht angenommen: {exc}."
                            " Es ist keine Aufgabe entstanden.",
                            IMAGES_FIELD,
                        ),
                        502,
                    )
            ready = draft
            try:
                number = send(
                    log,
                    subject,
                    lambda: client.create(ready),
                    created=f"unter #{parent.id}: {draft.title}"
                    + (f" (aus Aufgabe #{origin[0]})" if origin else "")
                    + (f" (Bilder: {len(images)})" if images else ""),
                )
            except TicketNotCreated as exc:
                logger.warning("Aufgabe unter %s nicht angelegt: %s", parent.id, exc)
                return failed(
                    FormError(f"Azure DevOps hat die Aufgabe abgelehnt: {exc}"), exc.status
                )
            order_id = ctx.repository.record(
                username=session.user.username,
                work_item_id=number,
                project=draft.project,
                parent_id=parent.id,
                path=path,
                title=draft.title,
                tenants=draft.tags,
                assigned_to=draft.assigned_to or "",
                task_id=origin[0] if origin else None,
            )
            logger.info(
                "Aufgabe %s unter %s angelegt von %s", number, parent.id, session.user.username
            )
            query = {f"l{depth}": str(value) for depth, value in enumerate(chosen) if value}
            target = f"{PREFIX}/?{urlencode({**query, 'created': order_id})}"
            # Aus einer Aufgabe heraus: dort vermerken und zurück zur Aufgabe. Gibt es sie
            # inzwischen nicht mehr, bleibt es bei der Bestätigung hier.
            if (
                origin
                and ctx.task_ticketed is not None
                and ctx.task_ticketed(
                    origin[0],
                    number,
                    session,
                    draft.title,
                    values["checklist"] == "1",
                    values["after"],
                )
            ):
                target = f"/{TASKS_APP}/{origin[0]}?tab=verweise&msg=ticket"
            if by_script:
                return JSONResponse(
                    {"id": number, "url": ctx.work_item_url(draft.project, number), "next": target}
                )
            return RedirectResponse(target, status_code=303)

        return await run_in_threadpool(handle)

    @router.get("/orders", response_class=HTMLResponse)
    def orders(request: Request, session: SessionDep) -> Response:
        # Seit 4.7.0: jeder die selbst angelegten, Admins alle.
        owner = owner_of(session)
        found = ctx.repository.orders(owner=owner)
        numbers = [order.work_item_id for order in found]
        facts = ctx.ticket_facts(numbers) if ctx.ticket_facts is not None and numbers else {}
        return ctx.render(
            request,
            "orders.html",
            session,
            orders=found,
            own_only=owner is not None,
            ticket_facts=facts or {},
            # Ohne Antwort bleibt die Zuweisung stehen, die beim Anlegen galt.
            facts_on=ctx.ticket_facts is not None and facts is not None,
            facts_failed=facts is None,
        )

    return router
