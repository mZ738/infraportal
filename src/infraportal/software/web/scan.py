"""Software: den SCCM-Client auf Servern neu abfragen lassen (seit 3.62.0).

Einstieg ist die Patch-Suche in „Server / Systeme“ (je Zeile und für alle Server, an denen der
Patch fehlt) und die Seite eines Servers. Mit einem Artikel stehen die Server zur Wahl, an denen
er fehlt oder nicht gefunden wurde; ohne Artikel alle Windows-Server mit einer Meldung.
"""

from __future__ import annotations

from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool

from ... import fielderrors
from ...lists import split_list
from ...repository import Session
from ...systems.patchsearch import (
    STATUS_MISSING,
    STATUS_NOT_FOUND,
    STATUS_TITLES,
    article_of,
    server_status,
)
from ...ui.kit import SessionDep, client_ip, require_write
from ..clientscan import SCAN_SCHEDULES
from .common import PREFIX
from .context import SoftwareContext
from .install import (
    FIELD_TITLES,
    MAX_ACCOUNT,
    MAX_PASSWORD,
    MAX_SERVERS,
    install_fields,
)

WANTED = (STATUS_MISSING, STATUS_NOT_FOUND)
"""Bei diesen Ständen kann ein neuer Scan etwas ändern."""


def create_router(ctx: SoftwareContext) -> APIRouter:
    router = APIRouter()
    render = ctx.render
    note = ctx.note

    def candidates(article: str) -> tuple[list, dict[int, str]]:
        """Server zur Wahl und, mit Artikel, ihr Stand aus der letzten vollen Abfrage."""
        targets = ctx.install_targets()
        if not article:
            return targets, {}
        found: dict[int, list] = {}
        for row in ctx.systems.patch_rows(article):
            found.setdefault(row.system_id, []).append(row.patch)
        states: dict[int, str] = {}
        for system in targets:
            status, _patch = server_status(
                found.get(system.id, []),
                sccm_reported=system.patches_reported,
                hotfix_reported=system.hotfixes_reported,
            )
            if status in WANTED:
                states[system.id] = status
        return [system for system in targets if system.id in states], states

    def filters(request: Request) -> tuple[str, str, str]:
        params = request.query_params
        return (
            article_of(params.get("article", "")),
            params.get("product", "").strip()[:200],
            params.get("environment", "").strip()[:200],
        )

    def page(
        request: Request,
        session: Session,
        article: str,
        *,
        chosen: list[str] | None,
        account: str,
        product: str,
        environment: str,
        error: fielderrors.FormError | str | None = None,
        status_code: int = 200,
    ) -> Response:
        every, states = candidates(article)
        products = {
            system_id: split_list(text) for system_id, text in ctx.systems.products().items()
        }
        environments = ctx.environments()
        product_choices = sorted(
            {name for system in every for name in products.get(system.id, ())}, key=str.casefold
        )
        environment_choices = sorted(
            {environments[system.id] for system in every if environments.get(system.id)},
            key=str.casefold,
        )
        product = product if product in product_choices else ""
        environment = environment if environment in environment_choices else ""
        kept = set(chosen or ())
        systems = [
            system
            for system in every
            if str(system.id) in kept
            or (
                (not product or product in products.get(system.id, ()))
                and (not environment or environments.get(system.id, "") == environment)
            )
        ]
        if chosen is None:
            # Vorgabe mit Artikel: alle gezeigten Server, an denen er fehlt. Ohne Artikel wählt
            # der Benutzer selbst.
            chosen = [
                str(system.id) for system in systems if states.get(system.id) == STATUS_MISSING
            ][:MAX_SERVERS]
        query = {
            key: value
            for key, value in (
                ("article", article),
                ("product", product),
                ("environment", environment),
            )
            if value
        }
        return render(
            request,
            "client_scan.html",
            session,
            article=article,
            kb=f"KB{article}" if article else "",
            systems=systems,
            total=len(every),
            product=product,
            environment=environment,
            product_choices=product_choices,
            environment_choices=environment_choices,
            server_products={
                system.id: ", ".join(products.get(system.id, ())) for system in systems
            },
            states={
                system.id: STATUS_TITLES[states[system.id]]
                for system in systems
                if system.id in states
            },
            chosen=set(chosen),
            account=account,
            error=error,
            titles=FIELD_TITLES,
            max_servers=MAX_SERVERS,
            wait_minutes=ctx.client_scan.wait_minutes,
            requery=ctx.client_scan.requery,
            actions=[title for _schedule, title in SCAN_SCHEDULES],
            query=urlencode(query),
            status_code=status_code,
        )

    @router.get("/sccm-scan", response_class=HTMLResponse)
    def scan_form(request: Request, session: SessionDep) -> Response:
        require_write(request)
        article, product, environment = filters(request)
        wanted = [value[:12] for value in request.query_params.getlist("system")][:MAX_SERVERS]
        return page(
            request,
            session,
            article,
            chosen=wanted or None,
            account=session.user.username,
            product=product,
            environment=environment,
        )

    @router.post("/sccm-scan", response_class=HTMLResponse)
    async def scan_start(request: Request, session: SessionDep) -> Response:
        require_write(request)
        article, product, environment = filters(request)
        # Das Passwort verlässt diese Funktion nur in Richtung der Aufträge.
        fields = await install_fields(request, session)
        wanted, account, password = fields.systems, fields.account, fields.password

        def handle() -> Response:
            def again(error: fielderrors.FormError | str, status: int = 400) -> Response:
                return page(
                    request,
                    session,
                    article,
                    chosen=wanted,
                    account=account,
                    product=product,
                    environment=environment,
                    error=error,
                    status_code=status,
                )

            systems, _states = candidates(article)
            known = {str(system.id): system for system in systems}
            servers = [known[value] for value in wanted if value in known]
            if not servers or len(servers) != len(wanted):
                return again(
                    fielderrors.FormError.one("system", "Bitte mindestens einen Server wählen.")
                )
            if len(servers) > MAX_SERVERS:
                return again(
                    fielderrors.FormError.one("system", f"Höchstens {MAX_SERVERS} Server je Start.")
                )
            if not account or len(account) > MAX_ACCOUNT:
                return again(fielderrors.FormError.one("account", "Bitte das Konto angeben."))
            if not password or len(password) > MAX_PASSWORD:
                return again(fielderrors.FormError.one("password", "Bitte das Passwort eingeben."))
            names = ", ".join(system.name for system in servers[:5])
            if len(servers) > 5:
                names += f" und {len(servers) - 5} weiteren"
            reason = f" wegen KB{article}" if article else ""
            job_ids, busy = ctx.client_scan.start(
                [(system.id, system.name) for system in servers],
                article=f"KB{article}" if article else "",
                actor=session.user.username,
                ip=client_ip(request),
                account=account,
                password=password,
                on_queued=lambda: note(
                    request,
                    session,
                    "SCCM-Neuabfrage starten",
                    f"{names}{reason} (Konto {account})",
                ),
            )
            if busy:
                busy_names = ", ".join(busy[:5]) + (" …" if len(busy) > 5 else "")
                return again(
                    f"Auf diesen Servern wartet oder läuft schon ein Auftrag: {busy_names}", 409
                )
            if len(job_ids) == 1:
                return RedirectResponse(f"{PREFIX}/jobs/{job_ids[0]}", status_code=303)
            return RedirectResponse(f"{PREFIX}/jobs?batch={job_ids[0]}", status_code=303)

        return await run_in_threadpool(handle)

    return router
