"""Software: Ein Produkt anlegen, ansehen, ändern, einlesen und löschen."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from ... import edits, fielderrors, followups, teamscope
from ...db import utc_now
from ...repository import Session
from ...teams import check_team
from ...ui.kit import SessionDep, can_write, posted, recorded, require_write
from .. import required
from ..repository import MAX_RULE, ORIGIN_ROOT, Product, ProductConflictError
from .common import (
    FIELD_TITLES,
    PREFIX,
    args_values,
    check_folder,
    check_name,
    logger,
    required_values,
    rule_values,
    standard_locked,
    team_required,
)
from .context import SoftwareContext


def gone(product: Product) -> followups.Gone:
    return followups.Gone("software/products", product.id, product.name, product.team)


def create_router(ctx: SoftwareContext) -> APIRouter:
    router = APIRouter()
    repository = ctx.repository
    scanner = ctx.scanner
    render = ctx.render
    note = ctx.note
    load = ctx.load

    def form_page(
        request: Request,
        session: Session,
        *,
        product: Product | None,
        values: dict[str, str],
        error: fielderrors.FormError | None = None,
    ) -> Response:
        return render(
            request,
            "product_form.html",
            session,
            product=product,
            values=values,
            error=error,
            titles=FIELD_TITLES,
            folder_editable=session.user.is_admin,
            team_required=team_required(),
            status_code=error.status_code if error else 200,
        )

    def require_folder_admin(session: Session) -> None:
        """Den Ordner eines Produkts legt nur ein Admin fest.

        Das Portal meldet sich an dem Dateiserver, den der Ordner nennt, mit dem Lesekonto
        an. Hier zählt deshalb ausnahmsweise die Admin-Rolle, nicht die Rolle in der
        Anwendung: Das Lesekonto verwalten auch sonst nur Admins.
        """
        if not session.user.is_admin:
            raise StarletteHTTPException(status_code=403)

    def require_unlocked(product: Product) -> None:
        """Standard-Software ändert nur, wer nicht auf Sachgebiete eingeschränkt ist."""
        if standard_locked(product):
            raise StarletteHTTPException(status_code=403)

    def validated(fields: dict[str, str]) -> tuple[str, str, str]:
        collector = fielderrors.Collector()
        name = folder = team = ""
        with collector.field("name"):
            name = check_name(fields["name"])
        with collector.field("folder"):
            folder = check_folder(fields["folder"])
        with collector.field("team"):
            # Seit 3.46.0 frei: leer = Standard-Software, die alle sehen.
            # Eingeschränkte geben weiter ein eigenes an.
            team = check_team(fields["team"], required=team_required())
        collector.raise_if_any()
        return name, folder, team

    @router.get("/products/new", response_class=HTMLResponse)
    def product_new_form(request: Request, session: SessionDep) -> Response:
        require_write(request)
        require_folder_admin(session)
        return form_page(
            request, session, product=None, values={"name": "", "folder": "", "team": ""}
        )

    @router.post("/products/new", response_class=HTMLResponse)
    async def product_new(request: Request, session: SessionDep) -> Response:
        require_write(request)
        require_folder_admin(session)
        fields = await posted(request, session, "name", "folder", "team")

        def handle() -> Response:
            try:
                name, folder, team = validated(fields)
                product_id = repository.add_product(name, folder, now=utc_now(), team=team)
            except fielderrors.FormError as exc:
                return form_page(request, session, product=None, values=fields, error=exc)
            except ProductConflictError as exc:
                return form_page(
                    request,
                    session,
                    product=None,
                    values=fields,
                    error=fielderrors.FormError.one("folder", str(exc)),
                )
            note(request, session, "Software-Produkt anlegen", f"{name} ({folder})")
            product = scanner.run_one(product_id)
            message = "added" if product is None or not product.scan_error else "scan_failed"
            return RedirectResponse(
                f"{PREFIX}/products/{product_id}?msg={message}", status_code=303
            )

        return await run_in_threadpool(handle)

    @router.get("/products/{product_id}", response_class=HTMLResponse)
    def product_detail(request: Request, product_id: int, session: SessionDep) -> Response:
        product = load(product_id)
        installations = repository.installations(product)
        return render(
            request,
            "product.html",
            session,
            product=product,
            latest=product.latest,
            installations=installations,
            update_count=sum(1 for i in installations if i.update),
            proposals=(
                repository.proposals(product)
                if can_write(request) and not product.is_assigned
                else []
            ),
            from_root=product.origin == ORIGIN_ROOT,
            max_rule=MAX_RULE,
            rule_form=edits.marked(rule_values(product)),
            args_form=edits.marked(args_values(product)),
            required_form=edits.marked(required_values(product)),
            locked=standard_locked(product),
            required_state=next(
                iter(
                    required.states(
                        [product],
                        ctx.install_targets(),
                        ctx.server_facts(),
                        [i.entry for i in installations],
                    )
                ),
                None,
            ),
        )

    def product_values(product: Product) -> dict[str, str]:
        return {"name": product.name, "folder": product.folder, "team": product.team}

    @router.get("/products/{product_id}/edit", response_class=HTMLResponse)
    def product_edit_form(request: Request, product_id: int, session: SessionDep) -> Response:
        require_write(request)
        product = load(product_id)
        require_unlocked(product)
        values = edits.marked(product_values(product))
        return form_page(request, session, product=product, values=values)

    @router.post("/products/{product_id}/edit", response_class=HTMLResponse)
    async def product_edit(request: Request, product_id: int, session: SessionDep) -> Response:
        require_write(request)
        fields = await posted(request, session, "name", "folder", "team", edits.SEEN)

        def handle() -> Response:
            product = load(product_id)
            require_unlocked(product)
            if not session.user.is_admin:
                # Der Ordner bleibt, was auch immer das Formular sendet.
                fields["folder"] = product.folder
            try:
                name, folder, team = validated(fields)
                with edits.guard(
                    repository.database,
                    f"software/products/{product.id}",
                    lambda: product_values(load(product_id)),
                    fields,
                    FIELD_TITLES,
                    session,
                ):
                    repository.update_product(product.id, name, folder, team)
            except edits.EditConflictError as exc:
                return form_page(
                    request, session, product=load(product_id), values=exc.values, error=exc
                )
            except fielderrors.FormError as exc:
                return form_page(request, session, product=product, values=fields, error=exc)
            except ProductConflictError as exc:
                return form_page(
                    request,
                    session,
                    product=product,
                    values=fields,
                    error=fielderrors.FormError.one("folder", str(exc)),
                )
            note(request, session, "Software-Produkt bearbeiten", f"{name} ({folder})")
            return RedirectResponse(f"{PREFIX}/products/{product.id}?msg=saved", status_code=303)

        return await run_in_threadpool(handle)

    @router.post("/products/{product_id}/scan")
    async def product_scan(request: Request, product_id: int, session: SessionDep) -> Response:
        require_write(request)
        await posted(request, session)
        await run_in_threadpool(load, product_id)

        def scan() -> Product | None:
            # Einlesen gleicht nur mit dem Ordner ab; auch Standard-Software (ohne Sachgebiet),
            # die ein Eingeschränkter sonst nicht ändern darf (teamscope.SHARED_WHEN_EMPTY).
            with teamscope.unrestricted():
                return scanner.run_one(product_id)

        product = await run_in_threadpool(scan)
        if product is None:
            return RedirectResponse(f"{PREFIX}/products/{product_id}?msg=run_busy", status_code=303)
        await run_in_threadpool(
            note,
            request,
            session,
            "Software-Produkt einlesen",
            product.name,
            "Lesefehler" if product.scan_error else "ok",
        )
        message = "scan_failed" if product.scan_error else "scanned"
        return RedirectResponse(f"{PREFIX}/products/{product_id}?msg={message}", status_code=303)

    @router.post("/products/{product_id}/rule")
    async def product_rule(request: Request, product_id: int, session: SessionDep) -> Response:
        """Regel bestätigen: aus einem Vorschlag oder von Hand (Schlüssel, Name, Hersteller)."""
        require_write(request)
        fields = await posted(request, session, "key", "name", "publisher", "reset", edits.SEEN)

        def handle() -> Response:
            product = load(product_id)
            require_unlocked(product)
            if fields["reset"] == "1":
                repository.set_rule(product.id, key="", name="", publisher="")
                note(request, session, "Software-Zuordnung zurücksetzen", product.name)
                return RedirectResponse(
                    f"{PREFIX}/products/{product.id}?msg=rule_reset", status_code=303
                )
            key = " ".join(fields["key"].split())[:MAX_RULE]
            name = " ".join(fields["name"].split())[:MAX_RULE]
            publisher = " ".join(fields["publisher"].split())[:MAX_RULE]
            if not key and not name:
                raise StarletteHTTPException(status_code=400)
            try:
                with edits.guard(
                    repository.database,
                    f"software/rules/{product.id}",
                    lambda: rule_values(load(product_id)),
                    {
                        "key": key,
                        "name": name,
                        "publisher": publisher,
                        edits.SEEN: fields[edits.SEEN],
                    },
                    {"key": "Uninstall-Schlüssel", "name": "Name", "publisher": "Hersteller"},
                    session,
                ):
                    repository.set_rule(product.id, key=key, name=name, publisher=publisher)
            except edits.EditConflictError:
                return RedirectResponse(
                    f"{PREFIX}/products/{product.id}?msg=edit_conflict#zuordnung", status_code=303
                )
            note(
                request,
                session,
                "Software-Zuordnung bestätigen",
                f"{product.name}: Schlüssel={key or '-'}, Name={name or '-'},"
                f" Hersteller={publisher or '-'}",
            )
            return RedirectResponse(
                f"{PREFIX}/products/{product.id}?msg=rule#zuordnung", status_code=303
            )

        return await run_in_threadpool(handle)

    @router.get("/products/{product_id}/delete", response_class=HTMLResponse)
    def product_delete_confirm(request: Request, product_id: int, session: SessionDep) -> Response:
        require_write(request)
        product = load(product_id)
        require_unlocked(product)
        return render(
            request,
            "confirm_delete.html",
            session,
            product=product,
            from_root=product.origin == ORIGIN_ROOT,
            followup=followups.preview(ctx.followups, request, [gone(product)]),
        )

    @router.post("/products/{product_id}/delete")
    async def product_delete(request: Request, product_id: int, session: SessionDep) -> Response:
        require_write(request)
        await posted(request, session)

        def handle() -> Response:
            product = load(product_id)
            require_unlocked(product)
            action = "Software-Produkt löschen"
            target = f"{product.name} ({product.folder})"
            # Seit 3.71.0: der Eintrag in der Transaktion der Löschung.
            with recorded(note, request, session, action, target) as entry:
                repository.delete_product(product.id)
            if entry.written:
                # Die Zeile, die sonst note schreibt (derselbe Logger).
                logger.info("%s: %s von %s (%s)", action, target, session.user.username, "ok")
            return RedirectResponse(
                f"{PREFIX}/?msg=deleted",
                status_code=303,
                background=followups.after_delete(ctx.followups, request, [gone(product)]),
            )

        return await run_in_threadpool(handle)

    return router
