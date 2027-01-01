"""Lizenzen und Zugänge: Liste, Formular und Löschen der Zugänge (seit 3.41.0)."""

from __future__ import annotations

import dataclasses
from datetime import date

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from ... import csvexport, edits, teamscope
from ...config import SYSTEMS_APP
from ...dates import format_day
from ...fielderrors import FormError
from ...followups import Gone
from ...followups import after_delete as followup_after
from ...followups import preview as followup_preview
from ...repository import Session
from ...runtime_settings import SettingsStore
from ...ui.kit import SessionDep, posted, require_write, sees
from .. import forms, lists
from ..accounts import names_account, uses_of
from ..evaluate import LEVEL_TITLES
from ..models import CRED_SERVICE, DETAIL_BY_HAND, SOURCES, Credential
from .common import _EXPIRY_SETTINGS, PREFIX
from .context import WebContext


def credential_gone(item: Credential) -> Gone:
    return Gone("licenses/credentials", item.id, item.name, item.team)


def create_router(ctx: WebContext) -> APIRouter:
    repository, sync = ctx.repository, ctx.sync
    router = APIRouter()

    @router.get("/credentials", response_class=HTMLResponse)
    def credentials(
        request: Request,
        session: SessionDep,
        level: str = "",
        q: str = "",
        source: str = "",
        hide: str = "",
        locked: str = "",
        team: str = "",
    ) -> Response:
        query = q.strip()[:200]
        chosen = ctx.team_filter(team)
        return ctx.render(
            request,
            "credentials.html",
            session,
            rows=lists.credential_rows(
                ctx.current().credentials, level, query, source, hide, locked, chosen
            ),
            team_options=ctx.team_options(),
            filters={
                "team": chosen,
                "level": level if level in LEVEL_TITLES else "",
                "q": query,
                "source": source if source in SOURCES else "",
                "hide": "1" if hide == "1" else "",
                "locked": "1" if locked == "1" else "",
            },
        )

    @router.get("/credentials.csv")
    def credentials_csv(
        request: Request,
        session: SessionDep,
        level: str = "",
        q: str = "",
        source: str = "",
        hide: str = "",
        locked: str = "",
        team: str = "",
    ) -> Response:
        rows = lists.credential_rows(
            ctx.current().credentials,
            level,
            q.strip()[:200],
            source,
            hide,
            locked,
            ctx.team_filter(team),
        )
        ctx.note(request, session, "Zugänge exportieren", f"{len(rows)} Zeilen", "ok")
        return csvexport.response(
            "zugaenge.csv",
            forms.CREDENTIAL_CSV,
            forms.credential_rows(rows),
        )

    def credential_form(
        request: Request,
        session: Session,
        item: Credential | None,
        values: dict[str, str],
        error: Exception | None = None,
    ) -> Response:
        # Unter welchen Diensten und Aufgaben das Konto läuft: nur, wer auch das Inventar sieht.
        inventory = (
            ctx.inventory()
            if item is not None
            and ctx.inventory is not None
            and names_account(item)
            and sees(request, SYSTEMS_APP)
            else None
        )
        return ctx.render(
            request,
            "credential_form.html",
            session,
            item=item,
            values=values,
            error=error,
            choices=ctx.system_choices(),
            expiry_editable=item is not None and sync.expiry_editable(item),
            pat_from_api=sync.pat_from_api,
            inventory=inventory,
            uses=uses_of(item, inventory) if item is not None and inventory is not None else [],
            restricted=teamscope.current() is not None,
            form_action=(
                f"{PREFIX}/credentials/{item.id}" if item else f"{PREFIX}/credentials/new"
            ),
            status_code=getattr(error, "status_code", 400) if error else 200,
        )

    @router.get("/credentials/new", response_class=HTMLResponse)
    def credential_new(
        request: Request, session: SessionDep, konto: str = "", server: str = ""
    ) -> Response:
        """``konto`` und ``server`` belegen das Formular vor (Seite „Konten ohne Zugang“)."""
        require_write(request)
        values = forms.credential_values(None)
        if konto:
            values |= {"name": konto[:200], "kind": CRED_SERVICE, "systems": server[:200]}
        return credential_form(request, session, None, values)

    @router.post("/credentials/new", response_class=HTMLResponse)
    async def credential_create(request: Request, session: SessionDep) -> Response:
        require_write(request)
        values = await posted(request, session, *forms.CREDENTIAL_FIELDS, max_fields=16)

        def handle() -> Response:
            try:
                data = forms.parse_credential(values, None, ctx.defaults, ctx.resolve_systems)
            except FormError as exc:
                return credential_form(request, session, None, values, exc)
            number = repository.save_credential(data)
            ctx.note(request, session, "Zugang anlegen", f"{data.name} (#{number})", "ok")
            return RedirectResponse(f"{PREFIX}/credentials?msg=saved", status_code=303)

        return await run_in_threadpool(handle)

    def load_credential(credential_id: int) -> Credential:
        item = repository.credential(credential_id)
        if item is None:
            raise StarletteHTTPException(status_code=404)
        return item

    @router.get("/credentials/{credential_id}", response_class=HTMLResponse)
    def credential_page(request: Request, session: SessionDep, credential_id: int) -> Response:
        item = load_credential(credential_id)
        values = edits.marked(forms.credential_values(item))
        return credential_form(request, session, item, values)

    @router.post("/credentials/{credential_id}", response_class=HTMLResponse)
    async def credential_update(
        request: Request, session: SessionDep, credential_id: int
    ) -> Response:
        require_write(request)
        sent = await posted(request, session, *forms.CREDENTIAL_FIELDS, edits.SEEN, max_fields=16)

        def handle() -> Response:
            item = load_credential(credential_id)
            editable = sync.expiry_editable(item)
            titles = forms.credential_titles(item, expiry_editable=editable)
            # Was die Quelle liefert, ist gesperrt; die Auswahl „Art“ schickt der Browser dann
            # gar nicht mit.
            supplied = {k: v for k, v in forms.credential_values(item).items() if k not in titles}
            values = {**sent, **supplied}
            try:
                data = forms.parse_credential(
                    values, item, ctx.defaults, ctx.resolve_systems, expiry_editable=editable
                )
            except FormError as exc:
                return credential_form(request, session, item, values, exc)
            try:
                with edits.guard(
                    ctx.database,
                    f"licenses/credential/{credential_id}",
                    lambda: forms.credential_values(load_credential(credential_id)),
                    values,
                    titles,
                    session,
                ):
                    item = load_credential(credential_id)
                    repository.save_credential(data, credential_id)
                    if editable and data.expires_on != item.expires_on:
                        store_expiry(request, session, item, data.expires_on)
            except edits.EditConflictError as exc:
                return credential_form(request, session, item, exc.values, exc)
            ctx.note(request, session, "Zugang ändern", f"{item.name} (#{credential_id})", "ok")
            return RedirectResponse(f"{PREFIX}/credentials?msg=saved", status_code=303)

        return await run_in_threadpool(handle)

    def store_expiry(
        request: Request, session: Session, item: Credential, expires: date | None
    ) -> None:
        """Ablauf des PAT: in die Einstellung (dieselbe wie unter Verwaltung),
        sofort in den Eintrag und in den laufenden Abruf, damit er das Datum nicht zurücksetzt."""
        key, field = _EXPIRY_SETTINGS[item.source]
        SettingsStore(ctx.database).replace({key: format_day(expires)}, session.user.username)
        sync.settings = dataclasses.replace(sync.settings, **{field: expires})
        repository.set_expiry(item.id, expires, DETAIL_BY_HAND if expires else "Ablauf unbekannt")
        shown = format_day(expires) or "entfernt"
        ctx.note(request, session, "Ablauf ändern", f"{item.name}: {shown}", "ok")

    @router.get("/credentials/{credential_id}/delete", response_class=HTMLResponse)
    def credential_delete_page(
        request: Request, session: SessionDep, credential_id: int
    ) -> Response:
        require_write(request)
        item = load_credential(credential_id)
        extra = (
            " Er kommt aus einer automatischen Quelle; liefert sie ihn noch, legt der nächste"
            " Abruf ihn neu an (ohne Server und Bemerkung)."
            if item.automatic
            else ""
        )
        return ctx.render(
            request,
            "confirm_delete.html",
            session,
            title=f"Zugang „{item.name}“ löschen?",
            extra=extra,
            action=f"{PREFIX}/credentials/{credential_id}/delete",
            cancel=f"{PREFIX}/credentials/{credential_id}",
            followup=followup_preview(ctx.followups, request, [credential_gone(item)]),
        )

    @router.post("/credentials/{credential_id}/delete")
    async def credential_delete(
        request: Request, session: SessionDep, credential_id: int
    ) -> Response:
        require_write(request)
        await posted(request, session)

        def handle() -> Response:
            item = load_credential(credential_id)
            # Seit 3.71.0: der Eintrag in der Transaktion der Löschung.
            with ctx.recorded(
                request, session, "Zugang löschen", f"{item.name} (#{credential_id})"
            ):
                repository.delete_credential(credential_id)
            return RedirectResponse(
                f"{PREFIX}/credentials?msg=deleted",
                status_code=303,
                background=followup_after(ctx.followups, request, [credential_gone(item)]),
            )

        return await run_in_threadpool(handle)

    return router
