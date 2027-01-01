"""Software: ein Produkt auf einem oder mehreren Servern installieren und die Aufträge dazu.

Installation auf einem Server seit 2.2.0, auf mehreren je Start seit 2.3.0.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from ... import edits, fielderrors
from ...dates import field_moment
from ...repository import Session
from ...security import tokens_equal
from ...ui.kit import SessionDep, can_write, client_ip, posted, require_write
from ..clientscan import KIND_SCAN
from ..deploy import (
    SCHEDULE_TITLES,
    SCHEDULE_WINDOW,
    Job,
    check_args,
    command,
    effective_args,
)
from ..patchdeploy import KIND_UPDATE
from ..repository import InstallerFile, Product
from .common import PREFIX, args_values, standard_locked
from .context import SoftwareContext
from .schedule import Scheduling
from .selection import NextOrder, asked_filter, next_order, product_places, select

FIELD_TITLES = {
    "system": "Server",
    "account": "Konto",
    "password": "Passwort",
    "when": "Zeitpunkt",
}
MAX_ACCOUNT = 200
MAX_PASSWORD = 256
MAX_SERVERS = 100
"""So viele Server je Start; mehr gehen in einem zweiten Start."""


@dataclass(frozen=True)
class InstallForm:
    systems: list[str]
    account: str
    password: str = field(repr=False)
    when: str = SCHEDULE_WINDOW
    at: str = ""
    """Datum und Uhrzeit in der Zeitzone der Anzeige: TT.MM.JJJJ HH:MM (``dates``)."""
    restart: bool = False
    """Neustart nach einem Update, wenn der Client ihn verlangt (seit 3.59.0, ``patches``)."""


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


async def install_fields(request: Request, session: Session) -> InstallForm:
    """Gewählte Server, Konto, Passwort und Zeitpunkt nach geprüftem CSRF-Token."""
    async with request.form(max_files=0, max_fields=MAX_SERVERS + 10) as form:
        token = form.get("csrf_token")
        if not tokens_equal(_text(token), session.csrf_token):
            raise StarletteHTTPException(status_code=403)
        chosen = [value for value in form.getlist("system") if isinstance(value, str)]
        account = _text(form.get("account"))
        password = _text(form.get("password"))
        when = _text(form.get("when")) or SCHEDULE_WINDOW
        at = _text(form.get("at"))[:20]
        restart = _text(form.get("restart")) == "1"
    return InstallForm(
        systems=list(dict.fromkeys(chosen)),
        account=account.strip(),
        password=password,
        when=when if when in SCHEDULE_TITLES else SCHEDULE_WINDOW,
        at=field_moment(at.strip()),
        restart=restart,
    )


def create_router(ctx: SoftwareContext) -> APIRouter:
    router = APIRouter()
    render = ctx.render
    note = ctx.note
    load = ctx.load
    installer = ctx.installer
    targets = ctx.install_targets
    timeout_minutes = ctx.settings.software.install_timeout_minutes
    scheduling = Scheduling(ctx)
    server_windows = scheduling.server_windows
    schedule_for = scheduling.schedule_for

    def plan(product: Product) -> tuple[InstallerFile | None, str | None, str]:
        """Datei und Parameter; der dritte Wert nennt, warum nicht installiert werden kann."""
        file = product.latest
        if file is None:
            return None, None, "Im Ordner liegt keine Datei mit lesbarer Version."
        arguments = effective_args(product.install_args, file.kind)
        if arguments is None:
            reason = (
                "Für diese Art von Installationsdatei kennt das Portal keine Parameter für die"
                " stille Installation. Bitte beim Produkt Parameter eintragen."
            )
            return file, None, reason
        return file, arguments, ""

    def install_page(
        request: Request,
        session: Session,
        product: Product,
        *,
        chosen: list[str],
        account: str,
        when: str = SCHEDULE_WINDOW,
        at: str = "",
        error: fielderrors.FormError | str | None = None,
        status_code: int = 200,
        preselect: bool = False,
    ) -> Response:
        file, arguments, blocked = plan(product)
        pick = select(
            ctx,
            targets(),
            set(chosen),
            *asked_filter(request),
            placed=product_places(ctx, product),
        )
        systems = pick.systems
        installed = {
            i.entry.system_id: (i.entry.version, i.update)
            for i in ctx.repository.installations(product)
        }
        if preselect and pick.narrowed:
            # Wer eingrenzt, will die Gezeigten; vorgewählt ist nur, wo das Produkt schon in
            # einer älteren Version liegt.
            chosen = [str(s.id) for s in systems if installed.get(s.id, ("", False))[1]]
            chosen = chosen[:MAX_SERVERS]
        preview = ""
        if file is not None and arguments is not None:
            program, text = command(
                file.kind,
                f"C:\\Windows\\Temp\\{file.file_name}",
                arguments,
                "C:\\Windows\\Temp\\portal-install-<Nummer>.log",
            )
            preview = f"{program} {text}".strip()
        return render(
            request,
            "install.html",
            session,
            product=product,
            file=file,
            blocked=blocked,
            preview=preview,
            systems=systems,
            pick=pick,
            chosen=set(chosen),
            installed=installed,
            account=account,
            error=error,
            titles=FIELD_TITLES,
            timeout_minutes=timeout_minutes,
            max_servers=MAX_SERVERS,
            server_windows=server_windows([system.id for system in systems]),
            windows_configured=scheduling.configured,
            when=when,
            at=at,
            schedule_titles=SCHEDULE_TITLES,
            may_now=session.user.is_admin,
            max_hours=scheduling.max_hours,
            status_code=status_code,
        )

    def following(request: Request, jobs: list[Job]) -> NextOrder | None:
        """„Weiter mit den übrigen Umgebungen“, nur für den, der installieren darf."""
        return next_order(ctx, jobs, MAX_SERVERS) if can_write(request) else None

    @router.get("/products/{product_id}/install", response_class=HTMLResponse)
    def install_form(request: Request, product_id: int, session: SessionDep) -> Response:
        require_write(request)
        chosen = [value[:12] for value in request.query_params.getlist("system")][:MAX_SERVERS]
        return install_page(
            request,
            session,
            load(product_id),
            chosen=chosen,
            account=session.user.username,
            preselect=not chosen,
        )

    @router.post("/products/{product_id}/install", response_class=HTMLResponse)
    async def install_start(request: Request, product_id: int, session: SessionDep) -> Response:
        require_write(request)
        # Das Passwort verlässt diese Funktion nur in Richtung der Aufträge.
        fields = await install_fields(request, session)
        wanted, account, password = fields.systems, fields.account, fields.password

        def handle() -> Response:
            product = load(product_id)
            file, arguments, blocked = plan(product)

            def again(error: fielderrors.FormError | str, status: int = 400) -> Response:
                return install_page(
                    request,
                    session,
                    product,
                    chosen=wanted,
                    account=account,
                    when=fields.when,
                    at=fields.at,
                    error=error,
                    status_code=status,
                )

            if file is None or arguments is None:
                return again(blocked)
            known = {str(system.id): system for system in targets()}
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
            timing = schedule_for(fields, servers, session.user.is_admin)
            if isinstance(timing, fielderrors.FormError):
                return again(timing)
            starts, recheck, summary = timing
            # Seit 3.39.2 vor dem Start der Arbeit, nicht danach (siehe Installer.start).
            job_ids, busy = installer.start(
                product,
                file,
                arguments,
                [(system.id, system.name) for system in servers],
                actor=session.user.username,
                ip=client_ip(request),
                account=account,
                password=password,
                on_queued=lambda: note(
                    request,
                    session,
                    "Software-Installation starten",
                    f"{product.name} {file.version} auf {names} (Konto {account}"
                    + (f", {summary}" if summary else "")
                    + ")",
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

    @router.post("/products/{product_id}/args")
    async def product_args(request: Request, product_id: int, session: SessionDep) -> Response:
        require_write(request)
        fields = await posted(request, session, "args", edits.SEEN)

        def handle() -> Response:
            product = load(product_id)
            if standard_locked(product):
                raise StarletteHTTPException(status_code=403)

            def back(message: str) -> Response:
                return RedirectResponse(
                    f"{PREFIX}/products/{product.id}?msg={message}#installation", status_code=303
                )

            try:
                arguments = check_args(fields["args"])
            except ValueError:
                return back("args_invalid")
            try:
                with edits.guard(
                    ctx.repository.database,
                    f"software/args/{product.id}",
                    lambda: args_values(load(product_id)),
                    {"args": arguments, edits.SEEN: fields[edits.SEEN]},
                    {"args": "Parameter"},
                    session,
                ):
                    ctx.repository.set_install_args(product.id, arguments)
            except edits.EditConflictError:
                return back("edit_conflict")
            note(
                request,
                session,
                "Software-Parameter ändern",
                f"{product.name}: {arguments or 'Vorgabe der Art'}",
            )
            return back("args")

        return await run_in_threadpool(handle)

    @router.get("/jobs", response_class=HTMLResponse)
    def job_list(request: Request, session: SessionDep, batch: str = "") -> Response:
        batch_id = int(batch) if batch.isdigit() and len(batch) < 12 else None
        jobs = installer.jobs.batch(batch_id) if batch_id is not None else installer.jobs.recent()
        if batch_id is not None and not jobs:
            raise StarletteHTTPException(status_code=404)
        return render(
            request,
            "jobs.html",
            session,
            jobs=jobs,
            batch_id=batch_id,
            active=sum(1 for job in jobs if job.running),
            planned=any(job.planned for job in jobs),
            may_install=can_write(request),
            following=following(request, jobs) if batch_id is not None else None,
        )

    @router.get("/jobs/{job_id}", response_class=HTMLResponse)
    def job_detail(request: Request, job_id: int, session: SessionDep) -> Response:
        job = installer.jobs.get(job_id)
        if job is None:
            raise StarletteHTTPException(status_code=404)
        batch = installer.jobs.batch(job.batch_id) if job.batch_id is not None else [job]
        return render(
            request,
            "job.html",
            session,
            job=job,
            together=len(batch),
            may_install=can_write(request),
            following=following(request, batch),
            schedule_titles=SCHEDULE_TITLES,
        )

    @router.post("/jobs/{job_id}/cancel")
    async def job_cancel(request: Request, job_id: int, session: SessionDep) -> Response:
        """Wartende Aufträge abbrechen (seit 3.45.0); laufende laufen zu Ende."""
        require_write(request)
        fields = await posted(request, session, "scope")

        def handle() -> Response:
            job = installer.jobs.get(job_id)
            if job is None:
                raise StarletteHTTPException(status_code=404)
            whole = fields["scope"] == "batch" and job.batch_id is not None
            jobs = installer.jobs.batch(job.batch_id) if whole and job.batch_id else [job]
            waiting = [item for item in jobs if item.state == "queued"]
            count = installer.cancel([item.id for item in waiting], session.user.username)
            servers = ", ".join(item.system for item in waiting[:5])
            what = f"{job.product} {job.version}".strip()
            note(
                request,
                session,
                "Patch-Installation abbrechen"
                if job.kind == KIND_UPDATE
                else "SCCM-Neuabfrage abbrechen"
                if job.kind == KIND_SCAN
                else "Software-Installation abbrechen",
                f"{what}: {count} wartende ({servers or 'keine'})",
                "ok" if count else "nichts zu tun",
            )
            if whole:
                return RedirectResponse(f"{PREFIX}/jobs?batch={job.batch_id}", status_code=303)
            return RedirectResponse(f"{PREFIX}/jobs/{job.id}", status_code=303)

        return await run_in_threadpool(handle)

    return router
