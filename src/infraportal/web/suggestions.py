"""Vorschlagslisten."""

from __future__ import annotations

from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from ..audit import note as audit_note
from ..config import FIREWALL_APP, SYSTEMS_APP
from ..fielderrors import FormError
from ..repository import Session
from ..suggestions import SYSTEM_FIELD, SuggestionField, UnknownFieldError
from ..ui.kit import recorded
from .common import _MAX_ADD_FORM_BYTES, logger
from .context import PortalContext

_MAX_TARGET = 200


def _target(field: SuggestionField, values: list[str], suffix: str = "") -> str:
    """Ziel im Änderungsprotokoll (seit 3.45.0): Liste und Werte statt nur der
    Adresse. Was nicht in die 200 Zeichen der Spalte passt, endet mit „…“."""
    text = f"{field.title}: " + ", ".join(values) + suffix
    return text if len(text) <= _MAX_TARGET else text[: _MAX_TARGET - 1] + "…"


def create_router(ctx: PortalContext) -> APIRouter:
    router = APIRouter()
    settings = ctx.settings
    suggestion_store = ctx.suggestion_store
    current_session = ctx.current_session
    render = ctx.render
    read_form = ctx.read_form
    redirect = ctx.redirect
    login_redirect = ctx.login_redirect
    audit = ctx.audit

    def note(request: Request, session: Session, action: str, target: str) -> None:
        audit_note(request, audit, session.user.username, action, target=target)

    # Seit 2.5.0 legt man Server in Server / Systeme an und benennt sie dort um (ohne diese im
    # Firewall-Management). Die Liste „Server / System“ zeigt dann nur noch die Server.
    servers_url = (
        f"/{SYSTEMS_APP}/"
        if settings.is_enabled(SYSTEMS_APP)
        else f"/{FIREWALL_APP}/"
        if settings.is_enabled(FIREWALL_APP)
        else ""
    )
    servers_title = (
        "Server / Systeme" if settings.is_enabled(SYSTEMS_APP) else "Firewall-Management"
    )

    def servers_locked(field: SuggestionField) -> bool:
        return field.name == SYSTEM_FIELD and bool(servers_url)

    def locked_page(request: Request, session: Session, field: SuggestionField) -> Response:
        message = (
            f"Server legt man in {servers_title} an und benennt sie dort um"
            " („Server anlegen“, auf der Seite eines Servers „Bearbeiten“)."
        )
        return suggestions_page(request, session, field, error=message, status_code=400)

    # --- Vorschlagslisten ------------------------------------------------------------------

    def source_apps(field: SuggestionField) -> list[str]:
        return sorted({source.app for source in field.sources if settings.is_enabled(source.app)})

    def may_read(session: Session, field: SuggestionField) -> bool:
        return session.user.is_admin or any(session.user.can_use(app) for app in source_apps(field))

    def may_write(session: Session, field: SuggestionField, *, every: bool = False) -> bool:
        """Darf der Benutzer die Liste ändern?

        Es zählt die Rolle in den Anwendungen, die das Feld verwenden: „Benutzer“ in einer
        davon; soll die Änderung auch in die Datensätze (``every``), in jeder. Bis 2.6.3
        zählte die allgemeine Rolle: Wer keine Anwendung nutzen durfte, konnte über
        „Umbenennen“ trotzdem deren Daten ändern.
        """
        if session.user.is_admin:
            return True
        roles = [
            session.user.can_use(app) and session.user.within(app).can_write
            for app in source_apps(field)
        ]
        return bool(roles) and (all(roles) if every else any(roles))

    def require(allowed: bool) -> None:
        if not allowed:
            raise StarletteHTTPException(status_code=403)

    def suggestion_field(name: str) -> SuggestionField:
        try:
            return suggestion_store.get_field(name)
        except UnknownFieldError as exc:
            raise StarletteHTTPException(status_code=404) from exc

    def suggestions_page(
        request: Request,
        session: Session,
        field: SuggestionField,
        *,
        error: ValueError | str | None = None,
        status_code: int = 200,
        **context: object,
    ) -> Response:
        overview = [item for item in suggestion_store.overview() if may_read(session, item.field)]
        return render(
            request,
            "suggestions.html",
            session,
            active="suggestions",
            fields=overview,
            current=next(item for item in overview if item.field.name == field.name),
            may_write=may_write(session, field),
            may_apply=may_write(session, field, every=True),
            app_titles={a.id: a.title for a in settings.apps},
            servers_url=servers_url if servers_locked(field) else "",
            servers_title=servers_title,
            error=error,
            status_code=status_code,
            **context,
        )

    @router.get("/suggestions", response_class=HTMLResponse)
    def suggestions_overview(request: Request) -> Response:
        session = current_session(request)
        if session is None:
            return login_redirect("/suggestions")
        query = request.query_params
        readable = [
            name for name in suggestion_store.fields if may_read(session, suggestion_field(name))
        ]
        require(bool(readable))
        field = suggestion_field(query.get("field") or readable[0])
        require(may_read(session, field))
        renamed = query.get("renamed", "")
        return suggestions_page(
            request,
            session,
            field,
            renamed=int(renamed) if renamed.isascii() and renamed.isdigit() else None,
        )

    @router.post("/suggestions/{name}/add", response_class=HTMLResponse)
    async def suggestion_add(request: Request, name: str) -> Response:
        session = await run_in_threadpool(current_session, request)
        if session is None:
            return login_redirect("/suggestions")
        field = suggestion_field(name)
        form = await read_form(request, session.csrf_token, max_part_size=_MAX_ADD_FORM_BYTES)
        values = form.get("values", "")
        require(may_write(session, field))
        if servers_locked(field):
            return await run_in_threadpool(locked_page, request, session, field)

        def handle() -> Response:
            try:
                suggestion_store.add(field.name, values.splitlines())
            except ValueError as exc:
                return suggestions_page(
                    request,
                    session,
                    field,
                    error=FormError.one("values", str(exc)),
                    status_code=400,
                    draft=values,
                )
            logger.info("Vorschlagsliste %s durch %s ergänzt", field.name, session.user.username)
            added = [line.strip() for line in values.splitlines() if line.strip()]
            note(request, session, "Vorschlagsliste ergänzen", _target(field, added))
            return redirect(f"/suggestions?field={field.name}&msg=suggestion_added")

        return await run_in_threadpool(handle)

    @router.post("/suggestions/{name}/delete")
    async def suggestion_delete(request: Request, name: str) -> Response:
        session = await run_in_threadpool(current_session, request)
        if session is None:
            return login_redirect("/suggestions")
        field = suggestion_field(name)
        form = await read_form(request, session.csrf_token)
        require(may_write(session, field))
        if servers_locked(field):
            return await run_in_threadpool(locked_page, request, session, field)
        value = form.get("value", "")

        def handle() -> None:
            # Seit 3.71.0: der Eintrag in der Transaktion der Löschung.
            target = _target(field, [value])
            with recorded(note, request, session, "Vorschlagsliste kürzen", target):
                suggestion_store.delete(field.name, value)
            logger.info("Vorschlagsliste %s durch %s gekürzt", field.name, session.user.username)

        await run_in_threadpool(handle)
        return redirect(f"/suggestions?field={field.name}&msg=suggestion_deleted")

    @router.post("/suggestions/{name}/rename", response_class=HTMLResponse)
    async def suggestion_rename(request: Request, name: str) -> Response:
        session = await run_in_threadpool(current_session, request)
        if session is None:
            return login_redirect("/suggestions")
        field = suggestion_field(name)
        form = await read_form(request, session.csrf_token)
        require(may_write(session, field, every=form.get("apply") == "1"))
        if servers_locked(field):
            return await run_in_threadpool(locked_page, request, session, field)

        def handle() -> Response:
            try:
                changed = suggestion_store.rename(
                    field.name,
                    form.get("old", ""),
                    form.get("new", ""),
                    apply_to_records=form.get("apply") == "1",
                )
            except ValueError as exc:
                return suggestions_page(request, session, field, error=str(exc), status_code=400)
            logger.info(
                "Vorschlagsliste %s durch %s geändert (%d Einträge angepasst)",
                field.name,
                session.user.username,
                changed,
            )
            note(
                request,
                session,
                "Vorschlagsliste umbenennen",
                _target(
                    field,
                    [f"{form.get('old', '')} → {form.get('new', '')}"],
                    f" ({changed} Einträge angepasst)" if form.get("apply") == "1" else "",
                ),
            )
            query = {"field": field.name, "msg": "suggestion_renamed", "renamed": str(changed)}
            return redirect("/suggestions?" + urlencode(query))

        return await run_in_threadpool(handle)

    return router
