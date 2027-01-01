"""Server / Systeme: Namen angleichen, umbenennen, einlesen und löschen."""

from __future__ import annotations

from collections.abc import Sequence

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from ... import edits, followups, hostnames
from ...fielderrors import FormError
from ...security import tokens_equal
from ...ui.kit import SessionDep, posted, recorded, require_write
from ..load import LimitError, LoadStore, parse_limit
from ..models import INVENTORY_TITLES, SystemConflictError, SystemInUseError, SystemRecord
from ..owners import OwnerStore, chosen, describe
from .common import PREFIX, logger
from .context import SystemsContext
from .edit_values import LIMIT_TITLES, LOAD_TITLES, OWNER_TITLES, load_values, owner_values


def gone(system: SystemRecord, parts: Sequence[followups.Gone]) -> list[followups.Gone]:
    """Das System zuerst, dann seine Stammdaten und deren Firewall-Regeln (``parts``); das
    Sachgebiet erbt es von den Stammdaten."""
    team = parts[0].team if parts else ""
    return [followups.Gone("systems", system.id, system.name, team), *parts]


def rule_count(parts: Sequence[followups.Gone]) -> int:
    """Firewall-Regeln, die mit den Stammdaten gelöscht werden."""
    return max(0, len(parts) - 1)


def create_router(ctx: SystemsContext) -> APIRouter:
    router = APIRouter()
    settings = ctx.settings
    repository = ctx.repository
    render = ctx.render
    note = ctx.note
    load = ctx.load
    proposal = ctx.proposal
    names_page = ctx.names_page

    @router.get("/names", response_class=HTMLResponse)
    def names(request: Request, session: SessionDep, dns: str = "") -> Response:
        """Systeme mit älterem Kurznamen und ein Vorschlag für den FQDN (seit 1.33.0)."""
        require_write(request)
        return names_page(request, session, use_dns=dns == "1")

    @router.post("/names/apply", response_class=HTMLResponse)
    async def names_apply(request: Request, session: SessionDep) -> Response:
        require_write(request)
        use_dns = (await posted(request, session, "dns"))["dns"] == "1"

        def handle() -> Response:
            done, failed = 0, []
            for system in repository.incomplete_systems():
                name = proposal(system, use_dns)
                if not name:
                    continue
                try:
                    repository.rename_system(system.id, name)
                except SystemConflictError:
                    failed.append(system.name)
                    continue
                done += 1
                note(request, session, "Server umbenennen", f"{system.name} → {name}")
                logger.info(
                    "System %s von %s umbenannt in %s", system.name, session.user.username, name
                )
            text = f"{done} {'Name' if done == 1 else 'Namen'} übernommen."
            if failed:
                text += " Nicht übernommen, weil es den neuen Namen schon gibt: " + ", ".join(
                    failed
                )
            return names_page(
                request, session, use_dns=use_dns, result=("error" if failed else "success", text)
            )

        return await run_in_threadpool(handle)

    @router.get("/systems/{system_id}/rename", response_class=HTMLResponse)
    def system_rename_form(request: Request, system_id: int, session: SessionDep) -> Response:
        require_write(request)
        system = load(system_id)
        return render(
            request,
            "rename.html",
            session,
            system=system,
            value=proposal(system, False),
            form_seen=edits.mark({"name": system.name}),
            error="",
        )

    @router.post("/systems/{system_id}/rename", response_class=HTMLResponse)
    async def system_rename(request: Request, system_id: int, session: SessionDep) -> Response:
        require_write(request)
        fields = await posted(request, session, "name", "back", edits.SEEN)

        def handle() -> Response:
            system = load(system_id)

            def current() -> dict[str, str]:
                # Nach dem Umbenennen kann der Server in einem anderen aufgegangen sein.
                found = repository.get_system(system_id)
                return {"name": found.name if found else ""}

            try:
                name = hostnames.complete(fields["name"], settings.dns_search_suffixes)
                with edits.guard(
                    repository.database,
                    f"systems/rename/{system_id}",
                    current,
                    {"name": name, edits.SEEN: fields[edits.SEEN]},
                    {"name": "Name"},
                    session,
                ):
                    kept = repository.rename_system(system.id, name)
            except edits.EditConflictError as exc:
                system = load(system_id)
                if fields["back"] == "names":
                    return names_page(
                        request,
                        session,
                        use_dns=False,
                        result=("error", f"{exc} Der Server heißt jetzt {system.name}."),
                        status_code=exc.status_code,
                    )
                return render(
                    request,
                    "rename.html",
                    session,
                    system=system,
                    value=exc.values["name"],
                    form_seen=exc.values[edits.SEEN],
                    error=exc,
                    status_code=exc.status_code,
                )
            except (hostnames.HostnameError, SystemConflictError) as exc:
                if fields["back"] == "names":
                    return names_page(
                        request, session, use_dns=False, result=("error", str(exc)), status_code=400
                    )
                return render(
                    request,
                    "rename.html",
                    session,
                    system=system,
                    value=fields["name"],
                    form_seen=fields[edits.SEEN],
                    error=FormError.one("name", str(exc)),
                    status_code=400,
                )
            logger.info(
                "System %s von %s umbenannt in %s", system.name, session.user.username, name
            )
            note(request, session, "Server umbenennen", f"{system.name} → {name}")
            if fields["back"] == "names":
                return RedirectResponse(f"{PREFIX}/names?msg=renamed", status_code=303)
            return RedirectResponse(f"{PREFIX}/systems/{kept}?msg=renamed", status_code=303)

        return await run_in_threadpool(handle)

    @router.post("/systems/{system_id}/inventory")
    async def system_inventory(request: Request, system_id: int, session: SessionDep) -> Response:
        require_write(request)
        value = (await posted(request, session, "inventory"))["inventory"]

        def handle() -> Response:
            system = load(system_id)
            if value not in INVENTORY_TITLES:
                raise StarletteHTTPException(status_code=400)
            repository.set_inventory(system.id, value)
            logger.info(
                "Inventarisierung von %s durch %s: %s", system.name, session.user.username, value
            )
            note(request, session, "Inventarisierung ändern", f"{system.name}: {value}")
            return RedirectResponse(f"{PREFIX}/systems/{system.id}?msg=inventory", status_code=303)

        return await run_in_threadpool(handle)

    @router.post("/systems/{system_id}/external")
    async def system_external(request: Request, system_id: int, session: SessionDep) -> Response:
        """Kennzeichen „extern erreichbar“ setzen oder nehmen (seit 3.5.0)."""
        require_write(request)
        value = (await posted(request, session, "external"))["external"]

        def handle() -> Response:
            system = load(system_id)
            if value not in ("0", "1"):
                raise StarletteHTTPException(status_code=400)
            repository.set_external(system.id, value == "1")
            text = "ja" if value == "1" else "nein"
            logger.info(
                "Extern erreichbar von %s durch %s: %s", system.name, session.user.username, text
            )
            note(request, session, "Extern erreichbar ändern", f"{system.name}: {text}")
            return RedirectResponse(f"{PREFIX}/systems/{system.id}?msg=external", status_code=303)

        return await run_in_threadpool(handle)

    @router.post("/systems/{system_id}/load-limits")
    async def system_load_limits(request: Request, system_id: int, session: SessionDep) -> Response:
        """Eigene Schwellen der Auslastung eines Servers (seit 3.60.0); leer = Vorgabe."""
        require_write(request)
        form = await posted(
            request,
            session,
            "off",
            "cpu_warn",
            "cpu_critical",
            "memory_warn",
            "memory_critical",
            edits.SEEN,
        )

        def handle() -> Response:
            system = load(system_id)
            store = LoadStore(repository.database)
            try:
                values = {
                    name: parse_limit(
                        form[name], title, *((50, 100) if name.startswith("cpu") else (1, 50))
                    )
                    for name, title in LIMIT_TITLES.items()
                }
                with edits.guard(
                    repository.database,
                    f"systems/load/{system.id}",
                    lambda: load_values(store.for_system(system.id)),
                    form,
                    LOAD_TITLES,
                    session,
                ):
                    store.set_limits(system.id, off=form["off"] == "1", **values)
            except edits.EditConflictError:
                return RedirectResponse(
                    f"{PREFIX}/systems/{system.id}?msg=edit_conflict#auslastung", status_code=303
                )
            except LimitError:
                return RedirectResponse(
                    f"{PREFIX}/systems/{system.id}?msg=load_invalid#auslastung", status_code=303
                )
            text = (
                "aus"
                if form["off"] == "1"
                else ", ".join(
                    f"{key}={'Vorgabe' if value is None else value}"
                    for key, value in values.items()
                )
            )
            logger.info(
                "Schwellen der Auslastung von %s durch %s: %s",
                system.name,
                session.user.username,
                text,
            )
            note(request, session, "Schwellen der Auslastung ändern", f"{system.name}: {text}")
            return RedirectResponse(
                f"{PREFIX}/systems/{system.id}?msg=load_saved#auslastung", status_code=303
            )

        return await run_in_threadpool(handle)

    @router.post("/systems/{system_id}/owners")
    async def system_owners(request: Request, system_id: int, session: SessionDep) -> Response:
        """Person, Vertretung und Freitext (seit 3.66.0); leer = keine."""
        require_write(request)
        form = await posted(request, session, "owner", "deputy", "note", edits.SEEN)

        def handle() -> Response:
            system = load(system_id)
            back = f"{PREFIX}/systems/{system.id}"
            store = OwnerStore(repository.database)
            try:
                owner_id, deputy_id, text = chosen(form["owner"], form["deputy"], form["note"])
                with edits.guard(
                    repository.database,
                    f"systems/owners/{system.id}",
                    lambda: owner_values(store.get(system.id)),
                    form,
                    OWNER_TITLES,
                    session,
                ):
                    store.save(
                        system.id,
                        owner_id=owner_id,
                        deputy_id=deputy_id,
                        note=text,
                        by=session.user.username,
                    )
            except edits.EditConflictError:
                return RedirectResponse(f"{back}?msg=edit_conflict#angaben", status_code=303)
            except ValueError:
                return RedirectResponse(f"{back}?msg=owners_invalid#angaben", status_code=303)
            text = describe(store.get(system.id))
            logger.info(
                "Verantwortliche von %s durch %s: %s", system.name, session.user.username, text
            )
            note(request, session, "Verantwortliche ändern", f"{system.name}: {text}")
            return RedirectResponse(f"{back}?msg=owners_saved#angaben", status_code=303)

        return await run_in_threadpool(handle)

    @router.post("/systems/{system_id}/ssh-hostkey")
    async def system_accept_host_key(
        request: Request, system_id: int, session: SessionDep
    ) -> Response:
        """Den anderen Hostschlüssel eines Linux-Servers annehmen (seit 2.16.0)."""
        require_write(request)
        await posted(request, session)

        def handle() -> Response:
            system = load(system_id)
            accepted = ctx.inventory.accept_host_key(system.name)
            if accepted:
                logger.info(
                    "Hostschlüssel von %s durch %s angenommen", system.name, session.user.username
                )
                note(request, session, "SSH-Hostschlüssel annehmen", system.name)
            message = "hostkey_accepted" if accepted else "hostkey_none"
            return RedirectResponse(f"{PREFIX}/systems/{system.id}?msg={message}", status_code=303)

        return await run_in_threadpool(handle)

    @router.get("/systems/{system_id}/delete", response_class=HTMLResponse)
    def system_delete_confirm(request: Request, system_id: int, session: SessionDep) -> Response:
        require_write(request)
        system = load(system_id)
        parts = ctx.server_parts(system.id)
        return render(
            request,
            "confirm_delete.html",
            session,
            system=system,
            rules=rule_count(parts),
            followup=followups.preview(ctx.followups, request, gone(system, parts)),
        )

    @router.post("/systems/{system_id}/delete")
    async def system_delete(request: Request, system_id: int, session: SessionDep) -> Response:
        require_write(request)
        async with request.form(max_files=0, max_fields=4) as form:
            token = form.get("csrf_token")
            if not tokens_equal(token if isinstance(token, str) else "", session.csrf_token):
                raise StarletteHTTPException(status_code=403)

        def handle() -> Response:
            system = load(system_id)
            # Namen vorher lesen: Mit dem System verschwinden Stammdaten und Regeln.
            parts = ctx.server_parts(system.id)
            rules = rule_count(parts)
            target = f"{system.name} mit {rules} Firewall-Regel(n)" if rules else system.name
            try:
                # Seit 3.71.0: der Eintrag in der Transaktion der Löschung; wird der
                # Server noch verwendet, rollt beides zurück.
                with recorded(note, request, session, "Server löschen (Inventar)", target):
                    repository.delete_system(system.id)
            except SystemInUseError as exc:
                return render(
                    request,
                    "confirm_delete.html",
                    session,
                    system=system,
                    error=str(exc),
                    rules=rules,
                    followup=followups.preview(ctx.followups, request, gone(system, parts)),
                    status_code=400,
                )
            logger.info("System %s von %s gelöscht", target, session.user.username)
            return RedirectResponse(
                f"{PREFIX}/?msg=deleted",
                status_code=303,
                background=followups.after_delete(ctx.followups, request, gone(system, parts)),
            )

        return await run_in_threadpool(handle)

    return router
