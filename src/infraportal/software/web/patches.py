"""Software: ein bereitgestelltes Update über den SCCM-Client installieren (seit 3.59.0).

Einstieg ist die Patch-Suche in „Server / Systeme“. Installiert wird nur, wo das Update dem
Server bereitgestellt ist; Zeitpunkt, Konto und Aufträge wie bei der Installation eines Produkts.
"""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from ... import fielderrors
from ...lists import split_list
from ...repository import Session
from ...systems.updates import RESTART_STATES
from ...systems.updates import STATE_TITLES as CLIENT_STATES
from ...ui.kit import SessionDep, client_ip, require_write
from ..deploy import SCHEDULE_TITLES, SCHEDULE_WINDOW
from ..patchdeploy import RESTART_DELAY_SECONDS, kb, valid_article
from .common import PREFIX
from .context import SoftwareContext
from .install import (
    FIELD_TITLES,
    MAX_ACCOUNT,
    MAX_PASSWORD,
    MAX_SERVERS,
    install_fields,
)
from .schedule import Scheduling


def state_title(state: int | None) -> str:
    """Zustand der Bereitstellung, wie ihn die Seite des Servers nennt."""
    if state is None:
        return "unbekannt"
    return CLIENT_STATES.get(state, f"Zustand {state}")


def create_router(ctx: SoftwareContext) -> APIRouter:
    router = APIRouter()
    render = ctx.render
    note = ctx.note
    scheduling = Scheduling(ctx)
    timeout_minutes = ctx.settings.software.install_timeout_minutes

    def checked(article: str) -> str:
        """Nummer des Artikels ohne „KB“; 404, wenn sie nicht in ein Skript darf."""
        text = article.strip()
        if text[:2].casefold() == "kb" and text[2:].isdigit():
            text = text[2:]
        if not valid_article(text):
            raise StarletteHTTPException(status_code=404)
        return text

    def candidates(article: str) -> tuple[list, dict[int, int | None]]:
        """Windows-Server, denen das Update bereitgestellt und noch offen ist, mit dem Zustand
        aus der letzten vollen Abfrage."""
        states = ctx.systems.deployed_states(article)
        return [system for system in ctx.install_targets() if system.id in states], states

    def page(
        request: Request,
        session: Session,
        article: str,
        *,
        chosen: list[str] | None,
        account: str,
        when: str = SCHEDULE_WINDOW,
        at: str = "",
        restart: bool = False,
        error: fielderrors.FormError | str | None = None,
        status_code: int = 200,
        product: str = "",
        environment: str = "",
    ) -> Response:
        every, states = candidates(article)
        # Seit 3.61.0: Die Liste lässt sich auf ein Produkt und eine Umgebung eingrenzen, wie sie
        # am Server eingetragen sind. Zur Wahl steht nur, was unter den Servern vorkommt, denen
        # das Update bereitgestellt ist. Schon gewählte Server bleiben immer sichtbar.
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
            # Vorgabe: alle, auf denen noch zu installieren ist; wer nur auf den Neustart wartet,
            # bleibt frei.
            chosen = [
                str(system.id) for system in systems if states[system.id] not in RESTART_STATES
            ][:MAX_SERVERS]
        return render(
            request,
            "patch_install.html",
            session,
            article=article,
            kb=kb(article),
            patch_title=ctx.systems.update_title(article),
            systems=systems,
            total=len(every),
            product=product,
            environment=environment,
            product_choices=product_choices,
            environment_choices=environment_choices,
            server_products={
                system.id: ", ".join(products.get(system.id, ())) for system in systems
            },
            states={system.id: state_title(states[system.id]) for system in systems},
            restart_pending={
                system.id for system in systems if states[system.id] in RESTART_STATES
            },
            chosen=set(chosen),
            account=account,
            error=error,
            titles={**FIELD_TITLES, "restart": "Neustart"},
            timeout_minutes=timeout_minutes,
            max_servers=MAX_SERVERS,
            server_windows=scheduling.server_windows([system.id for system in systems]),
            windows_configured=scheduling.configured,
            when=when,
            at=at,
            restart=restart,
            restart_delay=RESTART_DELAY_SECONDS,
            schedule_titles=SCHEDULE_TITLES,
            may_now=session.user.is_admin,
            max_hours=scheduling.max_hours,
            status_code=status_code,
        )

    @router.get("/patches/{article}/install", response_class=HTMLResponse)
    def patch_form(request: Request, article: str, session: SessionDep) -> Response:
        require_write(request)
        wanted = [value[:12] for value in request.query_params.getlist("system")][:MAX_SERVERS]
        return page(
            request,
            session,
            checked(article),
            chosen=wanted or None,
            account=session.user.username,
            product=request.query_params.get("product", "").strip()[:200],
            environment=request.query_params.get("environment", "").strip()[:200],
        )

    @router.post("/patches/{article}/install", response_class=HTMLResponse)
    async def patch_start(request: Request, article: str, session: SessionDep) -> Response:
        require_write(request)
        number = checked(article)
        # Das Passwort verlässt diese Funktion nur in Richtung der Aufträge.
        fields = await install_fields(request, session)
        wanted, account, password = fields.systems, fields.account, fields.password

        def handle() -> Response:
            def again(error: fielderrors.FormError | str, status: int = 400) -> Response:
                return page(
                    request,
                    session,
                    number,
                    chosen=wanted,
                    account=account,
                    when=fields.when,
                    at=fields.at,
                    restart=fields.restart,
                    error=error,
                    status_code=status,
                    product=request.query_params.get("product", "").strip()[:200],
                    environment=request.query_params.get("environment", "").strip()[:200],
                )

            systems, _states = candidates(number)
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
            if fields.restart and not session.user.is_admin:
                return again(
                    fielderrors.FormError.one("restart", "Den Neustart dürfen nur Admins wählen.")
                )
            if not account or len(account) > MAX_ACCOUNT:
                return again(fielderrors.FormError.one("account", "Bitte das Konto angeben."))
            if not password or len(password) > MAX_PASSWORD:
                return again(fielderrors.FormError.one("password", "Bitte das Passwort eingeben."))
            timing = scheduling.schedule_for(fields, servers, session.user.is_admin)
            if isinstance(timing, fielderrors.FormError):
                return again(timing)
            starts, recheck, summary = timing
            names = ", ".join(system.name for system in servers[:5])
            if len(servers) > 5:
                names += f" und {len(servers) - 5} weiteren"
            details = [f"Konto {account}"]
            if summary:
                details.append(summary)
            if fields.restart:
                details.append("mit Neustart, wenn nötig")
            job_ids, busy = ctx.patch_installer.start(
                number,
                ctx.systems.update_title(number),
                [(system.id, system.name) for system in servers],
                restart=fields.restart,
                window_open=scheduling.window_open([system.id for system in servers]),
                actor=session.user.username,
                ip=client_ip(request),
                account=account,
                password=password,
                on_queued=lambda: note(
                    request,
                    session,
                    "Patch-Installation starten",
                    f"{kb(number)} auf {names} ({', '.join(details)})",
                ),
                schedule=fields.when,
                not_before=starts,
                recheck=recheck,
            )
            if busy:
                busy_names = ", ".join(busy[:5]) + (" …" if len(busy) > 5 else "")
                return again(
                    f"Auf diesen Servern wartet oder läuft schon eine Installation: {busy_names}",
                    409,
                )
            if len(job_ids) == 1:
                return RedirectResponse(f"{PREFIX}/jobs/{job_ids[0]}", status_code=303)
            return RedirectResponse(f"{PREFIX}/jobs?batch={job_ids[0]}", status_code=303)

        return await run_in_threadpool(handle)

    return router
