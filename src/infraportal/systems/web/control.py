"""Server / Systeme: einen Dienst starten und den Server neu starten (seit 3.51.0).

Beide Formulare fragen nach einem Konto mit lokalen Administratorrechten auf dem Server und
seinem Passwort, wie die Installation in der Anwendung Software. Öffnen darf sie jeder Benutzer
der Anwendung, auch „Nur-Lesen“: Ob jemand darf, entscheidet der Server am eingegebenen Konto.
Der ``AccessGuard`` lässt genau diese beiden Wege mit Nur-Lesen durch (``web/common.py``,
``_CONTROL_POSTS``). Jeder Versuch steht mit Benutzer, Konto und Ergebnis im Änderungsprotokoll,
ein Neustart auch mit dem Grund.
"""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from ... import edits, fielderrors
from ...db import utc_now
from ...repository import Session
from ...ui.kit import SessionDep, posted, require_write
from ..autostart import (
    MAX_ATTEMPTS,
    MAX_WAIT_MINUTES,
    MIN_WAIT_MINUTES,
    AutoStart,
    AutoStarter,
)
from ..control import (
    MAX_ACCOUNT,
    MAX_PASSWORD,
    MAX_REASON,
    MAX_SERVICE_NAME,
    RESTART_DELAY_SECONDS,
    SERVICE_WAIT_SECONDS,
    ControlError,
    ServerControl,
    restart_comment,
)
from ..models import INVENTORY_AUTO, Service, SystemRecord
from ..watch import KIND_SERVICE, KIND_TASK, KIND_TITLES, MAX_NAME, WatchStore, watchable
from .common import PREFIX, logger
from .context import SystemsContext
from .edit_values import AUTOSTART_TITLES, autostart_values

FIELD_TITLES = {"reason": "Grund", "account": "Konto", "password": "Passwort"}
START_DISABLED = "Disabled"


def create_router(
    ctx: SystemsContext, control: ServerControl, autostart: AutoStarter, watch: WatchStore
) -> APIRouter:
    router = APIRouter()
    repository = ctx.repository
    render = ctx.render
    note = ctx.note

    def windows(system_id: int) -> SystemRecord:
        """Nur Windows-Server; für alle anderen gibt es die Seiten nicht."""
        system = ctx.load(system_id)
        if system.os_family != "windows":
            raise StarletteHTTPException(status_code=404)
        return system

    def service_of(system: SystemRecord, name: str) -> Service:
        """Nur Dienste, die der Server gemeldet hat; der Name kommt nie ungeprüft zum Server."""
        wanted = name[:MAX_SERVICE_NAME]
        for service in repository.services(system.id):
            if service.name == wanted:
                return service
        raise StarletteHTTPException(status_code=404)

    def page(
        request: Request,
        session: Session,
        system: SystemRecord,
        *,
        service: Service | None = None,
        account: str,
        reason: str = "",
        error: fielderrors.FormError | str | None = None,
        status_code: int = 200,
    ) -> Response:
        return render(
            request,
            "control.html",
            session,
            system=system,
            service=service,
            account=account,
            reason=reason,
            error=error,
            titles=FIELD_TITLES,
            wait_seconds=SERVICE_WAIT_SECONDS,
            delay_seconds=RESTART_DELAY_SECONDS,
            # Seit 3.62.0: Dienste anderer Server, die von Diensten dieses Servers abhängen.
            dependents=(
                ctx.dependencies.graph().dependents_elsewhere(system.id)
                if service is None and ctx.dependencies is not None
                else []
            ),
            max_reason=MAX_REASON,
            status_code=status_code,
        )

    def credentials_error(account: str, password: str) -> fielderrors.FormError | None:
        errors: dict[str, str] = {}
        if not account or len(account) > MAX_ACCOUNT:
            errors["account"] = "Bitte das Konto angeben."
        if not password or len(password) > MAX_PASSWORD:
            errors["password"] = "Bitte das Passwort eingeben."  # noqa: S105 (Meldung)
        return fielderrors.FormError(errors) if errors else None

    def shown(exc: ControlError) -> fielderrors.FormError | str:
        """Eine abgewiesene Anmeldung gehört ans Passwort, alles andere über das Formular."""
        return fielderrors.FormError.one("password", str(exc)) if exc.auth else str(exc)

    @router.get("/systems/{system_id}/control/service", response_class=HTMLResponse)
    def service_form(
        request: Request, system_id: int, session: SessionDep, name: str = ""
    ) -> Response:
        system = windows(system_id)
        return page(
            request,
            session,
            system,
            service=service_of(system, name),
            account=session.user.username,
        )

    @router.post("/systems/{system_id}/control/service", response_class=HTMLResponse)
    async def service_start(request: Request, system_id: int, session: SessionDep) -> Response:
        # Das Passwort verlässt diese Funktion nur in Richtung des Servers.
        fields = await posted(request, session, "name", "account", "password")
        account, password = fields["account"].strip(), fields["password"]

        def handle() -> Response:
            system = windows(system_id)
            service = service_of(system, fields["name"])

            def again(error: fielderrors.FormError | str) -> Response:
                return page(
                    request,
                    session,
                    system,
                    service=service,
                    account=account,
                    error=error,
                    status_code=400,
                )

            invalid = credentials_error(account, password)
            if invalid is not None:
                return again(invalid)
            if service.start_type == START_DISABLED:
                return again(
                    "Der Dienst ist deaktiviert. Ein deaktivierter Dienst lässt sich nicht"
                    " starten; den Starttyp ändert das Portal nicht."
                )
            target = f"{system.name}: {service.name} als {account}"
            try:
                control.start_service(system.name, service.name, account, password)
            except ControlError as exc:
                logger.info(
                    "Dienst %s auf %s von %s nicht gestartet: %s",
                    service.name,
                    system.name,
                    session.user.username,
                    exc,
                )
                note(request, session, "Dienst starten", f"{target}: fehlgeschlagen ({exc})")
                return again(shown(exc))
            # Der Server hat „läuft“ gemeldet; die nächste Abfrage liest den Zustand ohnehin neu.
            repository.mark_service_running(system.id, service.name)
            logger.info(
                "Dienst %s auf %s von %s gestartet",
                service.name,
                system.name,
                session.user.username,
            )
            note(request, session, "Dienst starten", target)
            return RedirectResponse(
                f"{PREFIX}/systems/{system.id}?msg=service_started#services", status_code=303
            )

        return await run_in_threadpool(handle)

    @router.get("/systems/{system_id}/control/restart", response_class=HTMLResponse)
    def restart_form(request: Request, system_id: int, session: SessionDep) -> Response:
        return page(request, session, windows(system_id), account=session.user.username)

    @router.post("/systems/{system_id}/control/restart", response_class=HTMLResponse)
    async def restart(request: Request, system_id: int, session: SessionDep) -> Response:
        fields = await posted(request, session, "account", "password", "reason")
        account, password = fields["account"].strip(), fields["password"]
        reason = " ".join(fields["reason"].split())

        def handle() -> Response:
            system = windows(system_id)

            def again(error: fielderrors.FormError | str) -> Response:
                return page(
                    request,
                    session,
                    system,
                    account=account,
                    reason=reason[:MAX_REASON],
                    error=error,
                    status_code=400,
                )

            if not reason or len(reason) > MAX_REASON:
                return again(
                    fielderrors.FormError.one(
                        "reason", f"Bitte den Grund angeben, höchstens {MAX_REASON} Zeichen."
                    )
                )
            invalid = credentials_error(account, password)
            if invalid is not None:
                return again(invalid)
            target = f"{system.name} als {account}: {reason}"
            try:
                control.restart(
                    system.name, restart_comment(session.user.username, reason), account, password
                )
            except ControlError as exc:
                logger.info(
                    "Neustart von %s durch %s nicht angefordert: %s",
                    system.name,
                    session.user.username,
                    exc,
                )
                note(request, session, "Server neu starten", f"{target}: fehlgeschlagen ({exc})")
                return again(shown(exc))
            logger.info("Neustart von %s durch %s angefordert", system.name, session.user.username)
            note(request, session, "Server neu starten", target)
            return RedirectResponse(
                f"{PREFIX}/systems/{system.id}?msg=restart_requested", status_code=303
            )

        return await run_in_threadpool(handle)

    # --- Automatischer Start je Dienst ---------------------------------------------------------

    def queried(system_id: int) -> SystemRecord:
        """Nur Server, die das Portal selbst abfragt: Der Start läuft mit dem Konto der Abfrage."""
        system = windows(system_id)
        if system.inventory != INVENTORY_AUTO or not ctx.settings.inventory.enabled:
            raise StarletteHTTPException(status_code=404)
        return system

    def autostart_page(
        request: Request,
        session: Session,
        system: SystemRecord,
        service: Service,
        *,
        values: dict[str, str],
        current: AutoStart | None,
        error: fielderrors.FormError | None = None,
    ) -> Response:
        return render(
            request,
            "autostart.html",
            session,
            system=system,
            service=service,
            values=values,
            current=current,
            # Seit 3.62.0 eine eigene Einstellung des Dienstes (web/dependencies.py).
            requirements=autostart.store.requirements_for(system.id).get(service.name, ()),
            error=error,
            titles={"attempts": "Versuche", "wait": "Wartezeit"},
            max_attempts=MAX_ATTEMPTS,
            min_wait=MIN_WAIT_MINUTES,
            max_wait=MAX_WAIT_MINUTES,
            wait_seconds=SERVICE_WAIT_SECONDS,
            status_code=error.status_code if error else 200,
        )

    @router.get("/systems/{system_id}/services/autostart", response_class=HTMLResponse)
    def autostart_form(
        request: Request, system_id: int, session: SessionDep, name: str = ""
    ) -> Response:
        require_write(request)
        system = queried(system_id)
        service = service_of(system, name)
        current = autostart.store.for_system(system.id).get(service.name)
        return autostart_page(
            request,
            session,
            system,
            service,
            values=edits.marked(autostart_values(current)),
            current=current,
        )

    @router.post("/systems/{system_id}/services/autostart", response_class=HTMLResponse)
    async def autostart_save(request: Request, system_id: int, session: SessionDep) -> Response:
        require_write(request)
        fields = await posted(request, session, "name", "attempts", "wait", "mode", edits.SEEN)

        def handle() -> Response:
            system = queried(system_id)
            service = service_of(system, fields["name"])
            raw_attempts, raw_wait = fields["attempts"].strip(), fields["wait"].strip()
            errors: dict[str, str] = {}
            attempts = (
                int(raw_attempts) if raw_attempts.isascii() and raw_attempts.isdigit() else -1
            )
            if not 0 <= attempts <= MAX_ATTEMPTS:
                errors["attempts"] = f"Bitte keinen oder 1 bis {MAX_ATTEMPTS} Versuche wählen."
            wait = int(raw_wait) if raw_wait.isascii() and raw_wait.isdigit() else -1
            if not MIN_WAIT_MINUTES <= wait <= MAX_WAIT_MINUTES:
                errors["wait"] = (
                    f"Bitte eine Wartezeit von {MIN_WAIT_MINUTES} bis {MAX_WAIT_MINUTES} Minuten"
                    " angeben."
                )
            # "none" seit 3.62.0: Der Start wartet nicht auf die Abhängigkeiten.
            wanted_mode = fields["mode"] if fields["mode"] in ("any", "none") else "all"

            sent = {
                "attempts": raw_attempts[:4],
                "wait": raw_wait[:6],
                "mode": wanted_mode,
                edits.SEEN: fields[edits.SEEN],
            }

            def stored() -> AutoStart | None:
                return autostart.store.for_system(system.id).get(service.name)

            def again(values: dict[str, str], error: fielderrors.FormError) -> Response:
                return autostart_page(
                    request,
                    session,
                    system,
                    service,
                    values=values,
                    current=stored(),
                    error=error,
                )

            if errors:
                return again(sent, fielderrors.FormError(errors))
            try:
                with edits.guard(
                    repository.database,
                    f"systems/autostart/{system.id}/{service.name}",
                    lambda: autostart_values(stored()),
                    sent,
                    AUTOSTART_TITLES,
                    session,
                ):
                    autostart.store.save(
                        system.id,
                        service.name,
                        attempts,
                        wait,
                        require_any=wanted_mode == "any",
                        ignore_requirements=wanted_mode == "none",
                    )
            except edits.EditConflictError as exc:
                return again(exc.values, exc)
            setting = f"{attempts} Versuche, {wait} Minuten Abstand" if attempts else "keiner"
            saved = stored()
            if saved is not None and saved.requirements:
                setting += (
                    ", ohne auf die Abhängigkeiten zu warten"
                    if saved.ignore_requirements
                    else ", erst wenn "
                    + ("einer läuft: " if saved.require_any else "alle laufen: ")
                    + saved.requirement_titles
                )
            note(
                request,
                session,
                "Automatischen Start einstellen",
                f"{system.name}: {service.name}: {setting}",
            )
            return RedirectResponse(
                f"{PREFIX}/systems/{system.id}?msg=autostart_saved#services", status_code=303
            )

        return await run_in_threadpool(handle)

    # --- Überwachung je Dienst und Aufgabe -----------------------------------------------------

    @router.post("/systems/{system_id}/watch")
    async def watch_save(request: Request, system_id: int, session: SessionDep) -> Response:
        """Schaltet die Überwachung eines Dienstes oder einer Aufgabe ein oder aus."""
        require_write(request)
        fields = await posted(request, session, "kind", "name", "watch", "all")

        def handle() -> Response:
            system = ctx.load(system_id)
            kind, name = fields["kind"], fields["name"][:MAX_NAME]
            watched = fields["watch"] == "1"
            # Nur, was der Server gemeldet hat und die Prüfung überhaupt ansieht.
            if kind == KIND_SERVICE:
                known = any(s.name == name and watchable(s) for s in repository.services(system.id))
            elif kind == KIND_TASK:
                known = any(t.path == name for t in repository.tasks(system.id).get(system.id, []))
            else:
                known = False
            # Ein Eintrag zu etwas, das der Server nicht mehr meldet, lässt sich noch aufheben.
            if not known and not (watched and kind in KIND_TITLES and name):
                raise StarletteHTTPException(status_code=404)
            changed = watch.set_watched(
                system.id, kind, name, watched, by=session.user.username, now=utc_now()
            )
            if changed:
                note(
                    request,
                    session,
                    "Überwachung ändern",
                    f"{system.name}: {KIND_TITLES[kind]} {name}: {'an' if watched else 'aus'}",
                )
            anchor = "services" if kind == KIND_SERVICE else "aufgaben"
            more = "&dienste=alle" if kind == KIND_SERVICE and fields["all"] == "1" else ""
            msg = "watch_on" if watched else "watch_off"
            return RedirectResponse(
                f"{PREFIX}/systems/{system.id}?msg={msg}{more}#{anchor}", status_code=303
            )

        return await run_in_threadpool(handle)

    return router
