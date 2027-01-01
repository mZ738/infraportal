"""Monitoring: Wartungsfenster anlegen, ändern, löschen, Termine aussetzen (seit 3.66.0).

Die Seite selbst ist „Wartung“ (``silences.py``); hier stehen nur die Formular-Aktionen.
Wer im Monitoring schreiben darf, pflegt die Wartungsfenster der Server seiner Sachgebiete; ein
fremder Plan ist wie ein unbekannter (404, siehe ``teamscope``).

Seit 4.6.0 gibt es Wartungsfenster für alle Server und für ein Sachgebiet. Sie sieht jeder mit
Zugang; anlegen, ändern, löschen und einzelne Termine aussetzen darf nur, wer nicht auf
Sachgebiete eingeschränkt ist (``silences.may_broad``, sonst 403).
"""

from __future__ import annotations

import dataclasses
import logging
from datetime import date

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from starlette.concurrency import run_in_threadpool

from ... import edits, fielderrors
from ...dates import field_clock, field_day
from ...monthrules import NTH, WEEKDAYS
from ...repository import Session
from ...ui.kit import SessionDep, posted, recorded, require_write
from ..alertmanager import BundleError
from ..maintenance_scope import Scope, distinct_teams, resolve, wants_broad
from ..plans import (
    MAX_PLANS_PER_SERVER,
    RHYTHMS,
    Plan,
    PlanInput,
    PlanLimitError,
    PlanRepository,
    parse_form,
    schedule,
    withdraw,
)
from ..texts import FIELD_TITLES
from .context import MonitoringContext
from .silences import PLANS_PAGE, may_broad, page_renderer, require_broad

# Derselbe Logger wie für ``note`` in app.py, damit die Zeile gleich bleibt.
logger = logging.getLogger("infraportal.monitoring.web")

FIELDS = (
    "server",
    "rhythm",
    "nth",
    "weekday",
    "offset_days",
    "start_time",
    "duration",
    "valid_from",
    "valid_until",
    "comment",
)


def form_titles(plan: Plan) -> edits.Fields:
    """Die Felder des Formulars; wofür ein Plan gilt, lässt sich nicht ändern."""
    titles = {name: FIELD_TITLES[name] for name in ("offset_days", "start_time", "duration")}
    days = ", ".join(WEEKDAYS[day][:2] for day in plan.weekdays)
    return {
        "rhythm": edits.Field(FIELD_TITLES["rhythm"], RHYTHMS),
        "weekdays": edits.Field(
            FIELD_TITLES["weekdays"], {plan.form_values()["weekdays"]: days or "keine"}
        ),
        "nth": edits.Field(FIELD_TITLES["nth"], {str(n): title for n, title in NTH.items()}),
        "weekday": edits.Field(
            "Wochentag im Monat", {str(n): name for n, name in enumerate(WEEKDAYS)}
        ),
        **titles,
        "valid_from": FIELD_TITLES["valid_from"],
        "valid_until": FIELD_TITLES["valid_until"],
        "comment": FIELD_TITLES["comment"],
    }


def create_router(ctx: MonitoringContext) -> APIRouter:
    router = APIRouter()
    settings, client, system_repository = ctx.settings, ctx.client, ctx.system_repository
    service, redirect, note = ctx.service, ctx.redirect, ctx.note
    require_bundle, clean_comment = ctx.require_bundle, ctx.clean_comment
    page = page_renderer(ctx)
    plans = PlanRepository(system_repository.database)
    zone = settings.display_timezone

    def refresh() -> None:
        """Stummschaltungen gleich anlegen; scheitert das, holt es der nächste Abgleich nach."""
        try:
            schedule(plans, client, zone)
        except BundleError:
            return
        service.mirror_maintenance()

    def known(plan_id: int, *, broad_ok: bool = True) -> Plan:
        """Der Plan oder 404; ``broad_ok`` False: Ein Plan für alle Server oder ein Sachgebiet
        ist dann gesperrt (403), weil der Benutzer ihn nicht ändern darf."""
        plan = plans.get(plan_id)
        if plan is None:
            raise HTTPException(status_code=404)
        require_broad(broad_ok or not plan.target.broad)
        return plan

    async def read_form(request: Request, session: Session) -> tuple[dict[str, str], list[str]]:
        fields = await posted(request, session, *FIELDS, edits.SEEN, max_fields=30)
        # posted() hat das CSRF-Token geprüft; Starlette liefert dasselbe Formular erneut.
        form = await request.form()
        weekdays = [v for v in form.getlist("weekdays") if isinstance(v, str)]
        fields["weekdays"] = ",".join(weekdays)
        # So zeigt das Formular die Angaben nach einem Fehler wieder.
        fields["start_time"] = field_clock(fields["start_time"])
        for name in ("valid_from", "valid_until"):
            fields[name] = field_day(fields[name])
        return fields, weekdays

    def check(
        fields: dict[str, str], weekdays: list[str], *, plan: Plan | None, broad_ok: bool
    ) -> tuple[int | Scope, PlanInput]:
        """Geprüfte Angaben; ``plan`` ist der Plan, der geändert wird (sein Ziel bleibt)."""
        collector = fielderrors.Collector()
        target: int | Scope = 0
        data: PlanInput | None = None
        if plan is None:
            by_name = {s.name: s.id for s in system_repository.list_systems()}
            # Seit 4.6.0: „alle Server“ oder ein Sachgebiet nur ohne Einschränkung (403).
            require_broad(broad_ok or not wants_broad(fields["server"], by_name))
            with collector.field("server"):
                scope = resolve(
                    fields["server"], by_name, distinct_teams(system_repository.teams().values())
                )
                target = scope if scope.broad else by_name[scope.server]
                # Vorab für die Meldung am Feld; verbindlich zählt PlanRepository.add (in
                # derselben Transaktion wie die Anlage).
                if plans.count(target) >= MAX_PLANS_PER_SERVER:
                    where = "für diese Auswahl" if scope.broad else "je Server"
                    raise ValueError(f"Höchstens {MAX_PLANS_PER_SERVER} Wartungsfenster {where}.")
        try:
            data = parse_form(fields, weekdays)
        except ValueError as exc:
            name, _, text = str(exc).partition(": ")
            with collector.field(name):
                raise ValueError(text) from None
        comment = ""
        with collector.field("comment"):
            comment = clean_comment(fields["comment"])
            if not comment:
                raise ValueError("Bitte einen Grund angeben.")
        collector.raise_if_any()
        if data is None:  # nur der Form halber: ohne Daten gab es oben einen Fehler
            raise fielderrors.FormError({"rhythm": "Angaben nicht lesbar."})
        return target, dataclasses.replace(data, comment=comment)

    @router.post("/silences/plans", response_class=HTMLResponse)
    async def add_plan(request: Request, session: SessionDep) -> Response:
        require_write(request)
        fields, weekdays = await read_form(request, session)
        require_bundle()
        broad_ok = may_broad(request)

        def handle() -> Response:
            try:
                target, data = check(fields, weekdays, plan=None, broad_ok=broad_ok)
            except fielderrors.FormError as exc:
                return page(request, session, plan_values=fields, plan_error=exc, status_code=400)
            try:
                plan_id = plans.add(target, data, created_by=session.user.username)
            except PlanLimitError as exc:
                error = fielderrors.FormError({"server": str(exc)})
                return page(request, session, plan_values=fields, plan_error=error, status_code=400)
            refresh()
            plan = known(plan_id)
            note(
                request,
                session,
                "Wartungsfenster anlegen",
                f"{plan.target.title}: {plan.describe}",
            )
            return redirect(PLANS_PAGE, "plan_added")

        return await run_in_threadpool(handle)

    @router.post("/silences/plans/{plan_id}", response_class=HTMLResponse)
    async def change_plan(request: Request, plan_id: int, session: SessionDep) -> Response:
        require_write(request)
        fields, weekdays = await read_form(request, session)
        require_bundle()
        broad_ok = may_broad(request)

        def handle() -> Response:
            plan = known(plan_id, broad_ok=broad_ok)
            fields["server"] = plan.target.choice  # Wofür ein Plan gilt, bleibt.
            try:
                _, data = check(fields, weekdays, plan=plan, broad_ok=broad_ok)
            except fielderrors.FormError as exc:
                return page(
                    request,
                    session,
                    plan_values=fields,
                    plan_error=exc,
                    editing=plan_id,
                    status_code=400,
                )
            try:
                with edits.guard(
                    ctx.database,
                    f"monitoring/plans/{plan_id}",
                    lambda: known(plan_id, broad_ok=broad_ok).form_values(),
                    fields,
                    form_titles(plan),
                    session,
                ):
                    plans.update(plan_id, data)
            except edits.EditConflictError as exc:
                return page(
                    request,
                    session,
                    plan_values=exc.values,
                    plan_error=exc,
                    editing=plan_id,
                    status_code=exc.status_code,
                )
            withdraw(plans, client, plan_id)
            refresh()
            changed = known(plan_id)
            note(
                request,
                session,
                "Wartungsfenster ändern",
                f"{changed.target.title}: {changed.describe}",
            )
            return redirect(PLANS_PAGE, "plan_saved")

        return await run_in_threadpool(handle)

    @router.post("/silences/plans/{plan_id}/delete", response_class=HTMLResponse)
    async def delete_plan(request: Request, plan_id: int, session: SessionDep) -> Response:
        require_write(request)
        await posted(request, session)
        require_bundle()
        broad_ok = may_broad(request)

        def handle() -> Response:
            plan = known(plan_id, broad_ok=broad_ok)
            withdraw(plans, client, plan_id)
            action, target = "Wartungsfenster löschen", f"{plan.target.title}: {plan.describe}"
            # Seit 3.71.0: der Eintrag in der Transaktion der Löschung, nicht erst nach
            # dem Abgleich der Wartungsfenster.
            with recorded(note, request, session, action, target) as entry:
                plans.delete(plan_id)
            if entry.written:
                # Die Zeile, die sonst note schreibt.
                logger.info("%s: %s von %s", action, target, session.user.username)
            service.mirror_maintenance()
            return redirect(PLANS_PAGE, "plan_deleted")

        return await run_in_threadpool(handle)

    @router.post("/silences/plans/{plan_id}/skip", response_class=HTMLResponse)
    async def skip_day(request: Request, plan_id: int, session: SessionDep) -> Response:
        """Einen Termin aussetzen oder wieder aufnehmen; ausgesetzt endet auch ein laufender."""
        require_write(request)
        fields = await posted(request, session, "day", "skip")
        require_bundle()
        broad_ok = may_broad(request)

        def handle() -> Response:
            plan = known(plan_id, broad_ok=broad_ok)
            try:
                day = date.fromisoformat(fields["day"])
            except ValueError:
                raise HTTPException(status_code=400) from None
            skipped = fields["skip"] == "1"
            plans.skip(plan_id, day, skipped=skipped)
            if skipped:
                withdraw(plans, client, plan_id, day=day)
                service.mirror_maintenance()
            else:
                refresh()
            note(
                request,
                session,
                "Wartungstermin aussetzen" if skipped else "Wartungstermin wieder aufnehmen",
                f"{plan.target.title}: {day.strftime('%d.%m.%Y')}",
            )
            return redirect(PLANS_PAGE, "plan_skipped" if skipped else "plan_resumed")

        return await run_in_threadpool(handle)

    return router
