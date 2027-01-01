"""Monitoring: Seite „Runbooks“ - Anleitung je Alarmart und je Server (seit 3.66.0).

Die Vorgabe je Alarmart gilt für alle Sachgebiete. Seit 4.7.0 pflegt sie, wer im Monitoring
schreiben darf und nicht auf Sachgebiete eingeschränkt ist (wie die Wartung für alle Server,
``silences.may_broad``); bis 4.6 genügte das Schreibrecht. Abweichungen je Server nur für Server
der eigenen Sachgebiete (``teamscope`` über ``runbook_servers.system_id``).
Nach jeder Änderung gleicht das Portal die Regeln ab, damit die Annotation ``runbook_url`` stimmt.
"""

from __future__ import annotations

import re
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from starlette.concurrency import run_in_threadpool

from ... import edits, fielderrors
from ...repository import Session
from ...ui.kit import SessionDep, posted, require_write
from ..rules import alert_types
from ..runbooks import RunbookRepository, check_target
from ..texts import FIELD_TITLES
from .context import MonitoringContext
from .silences import may_broad, require_broad

_TEMPLATE = re.compile(r"\{\{.*?\}\}")
TAB = "server"
"""Kennung des Reiters „Je Server abweichend“ (Bereich ``#server``, ``?tab=server``)."""


def create_router(ctx: MonitoringContext) -> APIRouter:
    router = APIRouter()
    settings, system_repository, service = ctx.settings, ctx.system_repository, ctx.service
    render, redirect, note, titles = ctx.render, ctx.redirect, ctx.note, FIELD_TITLES
    runbooks = RunbookRepository(system_repository.database)

    def default_values(name: str, defaults: dict[str, tuple[str, str]]) -> dict[str, str]:
        """Das Formular einer Alarmart; das Feld heißt wie sie, denn jede hat ihr eigenes."""
        return {name: defaults.get(name, ("", ""))[0]}

    def page(
        request: Request,
        session: Session,
        *,
        values: dict[str, str] | None = None,
        error: object = None,
        bad: tuple[str, dict[str, str], Exception] | None = None,
        status_code: int = 200,
    ) -> Response:
        """``bad``: (Alarmart, Werte ihres Formulars, Fehler) einer abgelehnten Vorgabe."""
        # Beschreibungen enthalten Vorlagen von Prometheus ({{ $labels.server }}); hier nur „…“.
        types = [(n, _TEMPLATE.sub("…", s)) for n, s in alert_types(service.rule_inputs())]
        defaults = runbooks.defaults()
        servers = runbooks.servers()
        counts: dict[str, int] = {}
        for item in servers:
            counts[item.alertname] = counts.get(item.alertname, 0) + 1
        chosen = request.query_params.get("server", "")
        # Zwei Reiter. Vorn steht „Je Server“ nach einer Aktion dort (Fehler,
        # ?tab= der Weiterleitung) und mit vorgewähltem Server; ?open= nennt die Alarmart,
        # deren Zeile nach dem Speichern offen bleibt.
        on_servers = error is not None or bool(chosen) or request.query_params.get("tab") == TAB
        opened = bad[0] if bad else request.query_params.get("open", "")
        return render(
            request,
            "runbooks.html",
            session,
            types=types,
            defaults=defaults,
            forms={name: edits.marked(default_values(name, defaults)) for name, _ in types}
            | ({bad[0]: bad[1]} if bad else {}),
            servers=servers,
            counts=counts,
            can_default=may_broad(request),
            server_names=sorted(s.name for s in system_repository.list_systems()),
            values=values or {"server": chosen, "alertname": "", "target": ""},
            error=error,
            bad=bad,
            opened=opened,
            start_tab=TAB if on_servers else "alarmarten",
            titles=titles,
            status_code=status_code,
        )

    def resync() -> None:
        """Regeln neu schreiben; ein Fehler steht danach unter „Zustand“."""
        if settings.monitoring.enabled:
            service.sync()

    @router.get("/runbooks", response_class=HTMLResponse)
    def runbooks_page(request: Request, session: SessionDep) -> Response:
        return page(request, session)

    @router.post("/runbooks/default", response_class=HTMLResponse)
    async def set_default(request: Request, session: SessionDep) -> Response:
        require_write(request)
        # Seit 4.7.0: Die Vorgabe gilt für alle Sachgebiete; ein Eingeschränkter ändert sie nicht.
        require_broad(may_broad(request))
        fields = await posted(request, session, "alertname", "target", edits.SEEN)

        def handle() -> Response:
            known = {name for name, _ in alert_types(service.rule_inputs())}
            name = fields["alertname"]
            if name not in known:
                raise HTTPException(status_code=404)
            sent = {name: fields["target"], edits.SEEN: fields[edits.SEEN]}
            target = ""
            if fields["target"].strip():
                try:
                    target = check_target(fields["target"])
                except ValueError as exc:
                    return page(request, session, bad=(name, sent, exc), status_code=400)
            try:
                with edits.guard(
                    ctx.database,
                    f"monitoring/runbooks/{name}",
                    lambda: default_values(name, runbooks.defaults()),
                    sent,
                    {name: f"Runbook für {name}"},
                    session,
                ):
                    runbooks.set_default(name, target, by=session.user.username)
            except edits.EditConflictError as exc:
                bad = (name, exc.values, exc)
                return page(request, session, bad=bad, status_code=exc.status_code)
            note(
                request,
                session,
                "Runbook der Alarmart setzen" if target else "Runbook der Alarmart entfernen",
                f"{name}: {target}" if target else name,
            )
            resync()
            return redirect(
                f"/runbooks?open={quote(name)}", "runbook_saved" if target else "runbook_removed"
            )

        return await run_in_threadpool(handle)

    @router.post("/runbooks/server", response_class=HTMLResponse)
    async def set_server(request: Request, session: SessionDep) -> Response:
        require_write(request)
        fields = await posted(request, session, "server", "alertname", "target", "remove")

        def handle() -> Response:
            collector = fielderrors.Collector()
            system_id = 0
            target = ""
            remove = fields["remove"] == "1"
            with collector.field("server"):
                by_name = {s.name: s.id for s in system_repository.list_systems()}
                if fields["server"] not in by_name:
                    raise ValueError("Bitte einen Server aus der Liste wählen.")
                system_id = by_name[fields["server"]]
            with collector.field("alertname"):
                known = {name for name, _ in alert_types(service.rule_inputs())}
                # Entfernen geht auch für eine Alarmart, die es nicht mehr gibt.
                if not remove and fields["alertname"] not in known:
                    raise ValueError("Bitte eine Alarmart aus der Liste wählen.")
            if not remove:
                with collector.field("target"):
                    target = check_target(fields["target"])
            try:
                collector.raise_if_any()
            except fielderrors.FormError as exc:
                if remove:
                    raise HTTPException(status_code=404) from None
                return page(request, session, values=fields, error=exc, status_code=400)
            runbooks.set_server(system_id, fields["alertname"], target, by=session.user.username)
            note(
                request,
                session,
                "Runbook je Server entfernen" if remove else "Runbook je Server setzen",
                f"{fields['server']} · {fields['alertname']}" + ("" if remove else f": {target}"),
            )
            resync()
            return redirect(
                f"/runbooks?tab={TAB}", "runbook_removed" if remove else "runbook_saved"
            )

        return await run_in_threadpool(handle)

    return router
