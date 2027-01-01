"""Monitoring: Seite „Erreichbarkeit“ und Schreibwege der Prüfungen (seit 3.9.0).

Eigenes Modul, damit ``web.py`` unter der Grenze für Oberflächenmodule bleibt. Die Formulare
stehen auf der Serverseite der Anwendung „Server / Systeme“; geschrieben wird hier, mit der Rolle
der Anwendung Monitoring, und danach sofort abgeglichen.
"""

from __future__ import annotations

import logging
from urllib.parse import urlsplit

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from ... import edits
from ...config import SYSTEMS_APP
from ...db import utc_now
from ...repository import Session
from ...ui.kit import SessionDep, posted, recorded, require_write
from ..alertmanager import BundleError, probe_results
from ..external import ExternalProbes
from ..generate import prometheus_auth
from ..httptest import run_test
from ..probes import (
    CHECK_TITLES,
    KIND_HTTP,
    CheckError,
    HttpOptions,
    ProbeRepository,
    ProbeTarget,
    clean_check,
    clean_options,
    host_allowed,
)
from ..reachability import parent_values
from .context import MonitoringContext

# Derselbe Logger wie für ``note`` in app.py, damit die Zeile gleich bleibt.
logger = logging.getLogger("infraportal.monitoring.web")

CHECK_FIELDS = ("kind", "target", "keyword", "status_codes", "absent", "no_redirects", "skip_tls")


def _options(fields: dict[str, str]) -> HttpOptions:
    """Weitere Bedingungen aus dem Formular; die Kästchen heißen nach der Abweichung."""
    return HttpOptions(
        fields.get("status_codes", ""),
        fields.get("absent", ""),
        follow_redirects=not fields.get("no_redirects"),
        verify_tls=not fields.get("skip_tls"),
    )


def create_router(ctx: MonitoringContext) -> APIRouter:
    router = APIRouter()
    settings, database, service = ctx.settings, ctx.database, ctx.service
    system_repository, render, note = ctx.system_repository, ctx.render, ctx.note
    probe_repository = ProbeRepository(database)
    external = ExternalProbes(database, settings.monitoring.collector_stale_seconds)
    probe_networks = (
        *settings.inventory.extra_networks,
        *settings.certificates.monitoring.extra_networks,
    )

    @router.get("/probes", response_class=HTMLResponse)
    def probes_page(request: Request, session: SessionDep) -> Response:
        targets, _checks = service.probe_inputs()
        results: dict = {}
        error = ""
        if settings.monitoring.probes:
            try:
                results = probe_results(
                    settings.monitoring.prometheus_url,
                    headers=prometheus_auth(settings.monitoring),
                )
            except BundleError as exc:
                error = str(exc)
        rows = [
            (target, results.get((target.server, target.check, target.name)), "")
            for target in targets
        ]
        # Seit 3.10.0: Server auf „extern“ mit dem, was ihr Zulieferer zuletzt gemeldet hat.
        for item in external.results():
            rows.append(
                (
                    ProbeTarget(
                        "",
                        "",
                        server=item.server,
                        server_id=item.system_id,
                        check=item.check,
                        name=item.probe,
                        parent=item.parent,
                    ),
                    (item.success, item.duration),
                    item.collector,
                )
            )
        # Was nicht geht, zuerst; ohne Ergebnis davor (neu oder Prüfer stumm).
        rows.sort(key=lambda row: (row[1] is not None and row[1][0], row[0].server, row[0].check))
        return render(
            request,
            "probes.html",
            session,
            rows=rows,
            error=error,
            probes_enabled=settings.monitoring.probes,
            systems_enabled=settings.is_enabled(SYSTEMS_APP),
            check_titles=CHECK_TITLES,
            down=sum(1 for row in rows if row[1] is not None and not row[1][0]),
            unknown=sum(1 for row in rows if row[1] is None),
            collectors=external.collectors(),
            now=utc_now(),
            stale_seconds=external.stale_seconds,
        )

    def back_to_server(system_id: int, msg: str) -> RedirectResponse:
        return RedirectResponse(
            f"/{SYSTEMS_APP}/systems/{system_id}?msg={msg}#erreichbarkeit", status_code=303
        )

    def load_system(system_id: int) -> object:
        system = system_repository.get_system(system_id)
        if system is None:
            raise StarletteHTTPException(status_code=404)
        return system

    @router.post("/checks/{system_id}/add")
    async def check_add(request: Request, system_id: int, session: SessionDep) -> Response:
        require_write(request)
        fields = await posted(request, session, *CHECK_FIELDS, max_fields=10)

        def handle() -> Response:
            system = load_system(system_id)
            try:
                kind, target, keyword = clean_check(
                    fields["kind"], fields["target"], fields["keyword"]
                )
                if kind == KIND_HTTP and not host_allowed(
                    urlsplit(target).hostname or "", probe_networks
                ):
                    return back_to_server(system_id, "check_blocked")
                check = probe_repository.add(system_id, kind, target, keyword, _options(fields))
            except CheckError:
                return back_to_server(system_id, "check_invalid")
            note(request, session, "Prüfung anlegen", f"{system.name}: {check.title}")  # type: ignore[attr-defined]
            service.sync()
            return back_to_server(system_id, "check_added")

        return await run_in_threadpool(handle)

    def show_test(
        request: Request,
        session: Session,
        system: object,
        *,
        kind: str,
        target: str,
        keyword: str,
        options: HttpOptions,
        saved: bool,
        error: str = "",
    ) -> Response:
        result = None
        if not error:
            result = run_test(target, keyword, options, networks=probe_networks)
        return render(
            request,
            "check_test.html",
            session,
            system=system,
            kind=kind,
            target=target,
            keyword=keyword,
            options=options,
            saved=saved,
            error=error,
            result=result,
            systems_app=SYSTEMS_APP,
            external=getattr(system, "inventory", "") == "extern",
        )

    @router.post("/checks/{system_id}/test")
    async def check_test_new(request: Request, system_id: int, session: SessionDep) -> Response:
        """Seit 3.64.0: eine HTTP(S)-Prüfung vor dem Anlegen einmal abrufen, ohne zu speichern."""
        require_write(request)
        fields = await posted(request, session, *CHECK_FIELDS, max_fields=10)

        def handle() -> Response:
            system = load_system(system_id)
            raw_options = _options(fields)
            try:
                options = clean_options(fields["kind"], fields["keyword"], raw_options)
                kind, target, keyword = clean_check(
                    fields["kind"], fields["target"], fields["keyword"]
                )
                if kind != KIND_HTTP:
                    raise CheckError("Testen gibt es für HTTP(S)-Prüfungen.")
            except CheckError as exc:
                return show_test(
                    request,
                    session,
                    system,
                    kind=fields["kind"],
                    target=fields["target"],
                    keyword=fields["keyword"],
                    options=raw_options,
                    saved=False,
                    error=str(exc),
                )
            return show_test(
                request,
                session,
                system,
                kind=kind,
                target=target,
                keyword=keyword,
                options=options,
                saved=False,
            )

        return await run_in_threadpool(handle)

    @router.post("/checks/{system_id}/{check_id}/test")
    async def check_test_saved(
        request: Request, system_id: int, check_id: int, session: SessionDep
    ) -> Response:
        """Seit 3.64.0: eine eingetragene HTTP(S)-Prüfung einmal vom Portal aus abrufen."""
        require_write(request)
        await posted(request, session)

        def handle() -> Response:
            system = load_system(system_id)
            check = probe_repository.get(system_id, check_id)
            if check is None or check.kind != KIND_HTTP:
                raise StarletteHTTPException(status_code=404)
            return show_test(
                request,
                session,
                system,
                kind=check.kind,
                target=check.target,
                keyword=check.keyword,
                options=check.options,
                saved=True,
            )

        return await run_in_threadpool(handle)

    @router.post("/checks/{system_id}/{check_id}/delete")
    async def check_delete(
        request: Request, system_id: int, check_id: int, session: SessionDep
    ) -> Response:
        require_write(request)
        await posted(request, session)

        def handle() -> Response:
            system = load_system(system_id)
            # Seit 3.71.0: der Eintrag in der Transaktion der Löschung. Sie schreibt ihn
            # auch, wenn sie nichts trifft; deshalb vorher prüfen (bisher: 404 ohne Eintrag).
            check = probe_repository.get(system_id, check_id)
            if check is None:
                raise StarletteHTTPException(status_code=404)
            action = "Prüfung löschen"
            target = f"{system.name}: {check.title}"  # type: ignore[attr-defined]
            with recorded(note, request, session, action, target) as entry:
                probe_repository.delete(system_id, check_id)
            if entry.written:
                # Die Zeile, die sonst note schreibt.
                logger.info("%s: %s von %s", action, target, session.user.username)
            service.sync()
            return back_to_server(system_id, "check_deleted")

        return await run_in_threadpool(handle)

    @router.post("/checks/{system_id}/parent")
    async def check_parent(request: Request, system_id: int, session: SessionDep) -> Response:
        require_write(request)
        fields = await posted(request, session, "parent", edits.SEEN)
        raw = fields["parent"]

        def handle() -> Response:
            system = load_system(system_id)
            parent_id = int(raw) if raw.isascii() and raw.isdigit() and len(raw) < 12 else None
            if parent_id is not None and parent_id == probe_repository.parents().get(system_id):
                # Unverändert; den Server muss die Person dafür nicht sehen dürfen.
                return back_to_server(system_id, "parent_saved")
            parent = load_system(parent_id) if parent_id is not None else None
            try:
                with edits.guard(
                    database,
                    f"monitoring/parent/{system_id}",
                    lambda: parent_values(probe_repository.parents().get(system_id)),
                    fields,
                    {"parent": "Hängt ab von"},
                    session,
                ):
                    probe_repository.set_parent(system_id, parent_id)
            except edits.EditConflictError:
                return back_to_server(system_id, "parent_changed")
            except CheckError:
                return back_to_server(system_id, "parent_invalid")
            note(
                request,
                session,
                "Abhängigkeit ändern",
                f"{system.name}: {parent.name if parent is not None else 'keine'}",  # type: ignore[attr-defined]
            )
            service.sync()
            return back_to_server(system_id, "parent_saved")

        return await run_in_threadpool(handle)

    return router
