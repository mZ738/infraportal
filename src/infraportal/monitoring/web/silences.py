"""Monitoring: Seite „Wartung“ - Stummschaltungen ansehen, aufheben, Wartung einplanen.

Seit 3.55.0 auch die Seite „Quittiert“: Alarme, die eine Stummschaltung tragen.

Eigenes Modul seit 3.12.0, damit ``web.py`` unter der Grenze für Oberflächenmodule bleibt.

Seit 4.6.0 gilt eine Wartung für einen Server, für alle Server oder für ein Sachgebiet
(``maintenance_scope.py``). Eine Wartung für mehrere Server legt an, ändert und hebt auf, wer im
Monitoring schreiben darf und nicht auf Sachgebiete eingeschränkt ist (:func:`may_broad`).

Seit 4.7.0 sieht ein Eingeschränkter nur die Stummschaltungen, die ihn betreffen
(:func:`visible_silences`, Regel in ``maintenance_scope.concerns``), und nur diese hebt er
auf oder ändert ihren Grund. Die Stummschaltungen liegen im Alertmanager, nicht in der
Datenbank; die Einschränkung über die Verbindung (``teamscope``) erreicht sie nicht.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from ... import edits, fielderrors, teamscope
from ...dates import field_moment, parse_moment
from ...monthrules import NTH, WEEKDAYS
from ...repository import Session
from ...ui.kit import SessionDep, can_write, posted, require_write
from ..alertfilter import CLAIMS, AlertFilter, choices
from ..alertmanager import BundleError, Silence
from ..maintenance_scope import (
    CHOICE_ALL,
    CHOICE_TEAM,
    Scope,
    concerns,
    distinct_teams,
    resolve,
    wants_broad,
)
from ..plans import RHYTHMS, PlanRepository, default_plan_values
from ..texts import FIELD_TITLES
from .context import MonitoringContext

MAX_MAINTENANCE_HOURS = 24 * 14
UNLIMITED_AFTER = timedelta(days=365 * 5)
"""Ab diesem Abstand zeigt die Seite ein Ende als „unbegrenzt“ (Quittierung ohne Ende)."""


def may_broad(request: Request) -> bool:
    """Seit 4.6.0: Darf die Anfrage eine Wartung für alle Server oder ein Sachgebiet anlegen,
    ändern oder aufheben? Mit Schreibrecht im Monitoring und ohne Einschränkung auf Sachgebiete
    (Admins sind nie eingeschränkt). Wer eingeschränkt ist, sieht sie nur."""
    return can_write(request) and teamscope.current() is None


def require_broad(allowed: bool) -> None:
    if not allowed:
        raise StarletteHTTPException(status_code=403)


def visible_silences(silences: Iterable[Silence], servers: Iterable[str]) -> list[Silence]:
    """Seit 4.7.0: die Stummschaltungen, die die Anfrage sehen darf. Ohne Einschränkung alle;
    sonst die eines sichtbaren Servers (``servers`` kommt gefiltert aus der Datenbank) oder
    eines eigenen Sachgebiets und jede Wartung für mehrere Server. Seit 4.7.1 auch jede mit
    einem Matcher auf Ungleichheit: Sie gilt für alle Server außer dem genannten, also wie
    eine für mehrere Server (sichtbar, aber nicht änderbar)."""
    scope = teamscope.current()
    if scope is None:
        return list(silences)
    names = list(servers)
    return [s for s in silences if s.unequal or concerns(s.matchers, names, scope.allows)]


# Reiter der Seite „Wartung“: Kennung des Bereichs, auch in ``?tab=``.
TAB_SILENCES = "stummschaltungen"
TAB_PLANS = "wartungsfenster"
PLANS_PAGE = f"/silences?tab={TAB_PLANS}"
"""Ziel nach einer Aktion an einem Wartungsfenster: die Seite mit dessen Reiter vorn."""


def back_to(fields: Mapping[str, str]) -> str:
    """Zurück zur Seite, von der die Aktion kam, mit ihrem Filter; nur bekannte Ziele."""
    if fields["back"] != "acknowledged":
        return "/silences"
    return AlertFilter.from_query(fields["filter"]).path("/acknowledged")


def page_renderer(ctx: MonitoringContext) -> Callable[..., Response]:
    """Die Seite „Wartung“ als Funktion; ``plans.py`` zeigt sie nach einem Formularfehler."""
    settings, client, system_repository = ctx.settings, ctx.client, ctx.system_repository
    render, titles = ctx.render, FIELD_TITLES
    plans = PlanRepository(system_repository.database)

    def silences_page(
        request: Request,
        session: Session,
        *,
        values: dict[str, str] | None = None,
        error: object = None,
        plan_values: dict[str, str] | None = None,
        plan_error: object = None,
        editing: int | None = None,
        status_code: int = 200,
    ) -> Response:
        silences = []
        problem = ""
        if settings.monitoring.enabled:
            try:
                silences = [s for s in client.silences() if s.state != "expired"]
            except BundleError as exc:
                problem = str(exc)
        servers = sorted(s.name for s in system_repository.list_systems())
        silences = visible_silences(silences, servers)
        silences.sort(key=lambda s: s.starts_at or datetime.min.replace(tzinfo=UTC))
        can_broad = may_broad(request)
        # Seit 3.66.0: Wartungsfenster; ?server= wählt den Server vor, ?plan= öffnet einen Plan.
        chosen = request.query_params.get("server", "")
        if editing is None and request.query_params.get("plan", "").isdigit():
            found = plans.get(int(request.query_params["plan"]))
            if found is not None and (can_broad or not found.target.broad):
                editing = found.id
                plan_values = edits.marked(found.form_values())
        edited = plans.get(editing) if editing is not None else None
        # Der Reiter, der ohne Sprungmarke vorn steht: nach einer Aktion an einem
        # Wartungsfenster (Fehler, Bearbeiten, ?tab= der Weiterleitung) dessen Bereich.
        on_plans = (
            plan_error is not None
            or editing is not None
            or request.query_params.get("tab") == TAB_PLANS
        )
        zone = settings.display_timezone
        return render(
            request,
            "silences.html",
            session,
            silences=silences,
            unlimited_from=datetime.now(UTC) + UNLIMITED_AFTER,
            problem=problem,
            servers=servers,
            can_broad=can_broad,
            teams=distinct_teams(system_repository.teams().values()) if can_broad else [],
            choice_all=CHOICE_ALL,
            choice_team=CHOICE_TEAM,
            editing_title=edited.target.title if edited is not None else "",
            values=values or {"server": chosen, "start": "", "hours": "2", "comment": ""},
            error=error,
            plans=[(p, p.upcoming(zone)) for p in plans.list()],
            plan_values=plan_values or default_plan_values(chosen, zone),
            plan_error=plan_error,
            editing=editing,
            start_tab=TAB_PLANS if on_plans else TAB_SILENCES,
            now_date=datetime.now(UTC).astimezone(zone).date(),
            rhythms=RHYTHMS,
            weekdays=WEEKDAYS,
            nth_titles=NTH,
            titles=titles,
            status_code=status_code,
        )

    return silences_page


def create_router(ctx: MonitoringContext) -> APIRouter:
    router = APIRouter()
    settings, client, system_repository = ctx.settings, ctx.client, ctx.system_repository
    service, render, redirect, note = ctx.service, ctx.render, ctx.redirect, ctx.note
    require_bundle, load_alerts, clean_comment = (
        ctx.require_bundle,
        ctx.load_alerts,
        ctx.clean_comment,
    )
    silences_page = page_renderer(ctx)

    def require_changeable(silence_id: str) -> None:
        """Darf ein Eingeschränkter diese Stummschaltung aufheben oder ihren Grund ändern?
        Fragt den Alertmanager; nur nötig bei Benutzern, die nicht alles ändern dürfen.

        Seit 4.7.0: Was er nicht sieht (fremder Server, fremdes Sachgebiet, kein erkennbarer
        Bezug, unbekannte Kennung), gibt es für ihn nicht: 404 wie bei einem fremden Eintrag
        (``teamscope.TeamDenied``). Seit 4.6.0: eine Wartung für mehrere Server sieht er, ändert
        sie aber nicht: 403."""
        names = [s.name for s in system_repository.list_systems()]
        found = [s for s in visible_silences(client.silences(), names) if s.id == silence_id]
        if not found:
            raise teamscope.TeamDenied()
        require_broad(not found[0].broad and not found[0].unequal)

    @router.get("/silences", response_class=HTMLResponse)
    def silences(request: Request, session: SessionDep) -> Response:
        return silences_page(request, session)

    @router.get("/acknowledged", response_class=HTMLResponse)
    def acknowledged(request: Request, session: SessionDep) -> Response:
        """Seit 3.55.0: quittierte Alarme mit Stummschaltung; die Startseite zeigt sie nicht."""
        alerts, problem = load_alerts()
        alerts = [a for a in alerts if a.acknowledged]
        # Seit 5.0.0: dieselben Filter wie die Alarmliste.
        wanted = replace(AlertFilter.read(request.query_params), show="")
        total, options = len(alerts), choices(alerts, wanted)
        alerts = [a for a in alerts if wanted.matches(a, session.user.username)]
        by_id: dict[str, Silence] = {}
        if alerts:
            try:
                # Seit 4.7.0: einem Eingeschränkten nur die, die er auch ändern oder lesen darf.
                names = [s.name for s in system_repository.list_systems()]
                by_id = {s.id: s for s in visible_silences(client.silences(), names)}
            except BundleError as exc:
                problem = str(exc)
        rows = [(a, [by_id[i] for i in a.silenced_by if i in by_id]) for a in alerts]
        return render(
            request,
            "acknowledged.html",
            session,
            rows=rows,
            total=total,
            filter=wanted,
            choices=options,
            claims=CLAIMS,
            page="/acknowledged",
            problem=problem,
            can_broad=may_broad(request),
            unlimited_from=datetime.now(UTC) + UNLIMITED_AFTER,
        )

    @router.post("/silences/{silence_id}/expire", response_class=HTMLResponse)
    async def expire(request: Request, silence_id: str, session: SessionDep) -> Response:
        require_write(request)
        fields = await posted(request, session, "back", "filter")
        require_bundle()
        broad_ok = may_broad(request)
        back = back_to(fields)

        def handle() -> Response:
            try:
                if not broad_ok:
                    require_changeable(silence_id)
                client.expire_silence(silence_id)
            except BundleError:
                return redirect(back, "ack_failed")
            service.mirror_maintenance()
            note(request, session, "Stummschaltung aufheben", silence_id)
            return redirect(back, "expired")

        return await run_in_threadpool(handle)

    @router.post("/silences/{silence_id}/comment", response_class=HTMLResponse)
    async def change_comment(request: Request, silence_id: str, session: SessionDep) -> Response:
        """Seit 3.57.0: Grund einer Quittierung oder Wartung nachträglich ändern, z. B. um auf
        die Aufgabe zu verweisen, an der die Meldung hängt (#tasks/12)."""
        require_write(request)
        fields = await posted(request, session, "comment", "back", "filter")
        require_bundle()
        broad_ok = may_broad(request)
        back = back_to(fields)

        def handle() -> Response:
            try:
                comment = clean_comment(fields["comment"])
            except ValueError:
                return redirect(back, "comment_bad")
            if not comment:
                return redirect(back, "comment_bad")
            try:
                if not broad_ok:
                    require_changeable(silence_id)
                client.update_comment(silence_id, comment)
            except BundleError:
                return redirect(back, "comment_failed")
            note(request, session, "Grund einer Stummschaltung ändern", silence_id)
            return redirect(back, "comment_changed")

        return await run_in_threadpool(handle)

    @router.post("/silences/maintenance", response_class=HTMLResponse)
    async def maintenance(request: Request, session: SessionDep) -> Response:
        require_write(request)
        fields = await posted(request, session, "server", "start", "hours", "comment")
        require_bundle()
        broad_ok = may_broad(request)

        def handle() -> Response:
            collector = fielderrors.Collector()
            fields["start"] = field_moment(fields["start"])
            names = {s.name for s in system_repository.list_systems()}
            # Seit 4.6.0: „alle Server“ oder ein Sachgebiet nur ohne Einschränkung (403).
            require_broad(broad_ok or not wants_broad(fields["server"], names))
            target: Scope | None = None
            start: datetime | None = None
            hours = 0
            comment = ""
            with collector.field("server"):
                target = resolve(
                    fields["server"], names, distinct_teams(system_repository.teams().values())
                )
            with collector.field("start"):
                if fields["start"].strip():
                    start = parse_moment(fields["start"], settings.display_timezone)
                    if start < datetime.now(UTC) - timedelta(minutes=5):
                        raise ValueError("Der Beginn liegt in der Vergangenheit.")
            with collector.field("hours"):
                try:
                    hours = int(fields["hours"])
                except ValueError:
                    raise ValueError("Ganze Stunden angeben.") from None
                if not 1 <= hours <= MAX_MAINTENANCE_HOURS:
                    raise ValueError(f"1 bis {MAX_MAINTENANCE_HOURS} Stunden.")
            with collector.field("comment"):
                comment = clean_comment(fields["comment"])
                if not comment:
                    raise ValueError("Bitte einen Grund angeben.")
            try:
                collector.raise_if_any()
                if target is None:  # nur der Form halber: ohne Ziel gab es oben einen Fehler
                    raise fielderrors.FormError({"server": "Angaben nicht lesbar."})
                matchers, regex = target.matchers()
                client.create_silence(
                    matchers,
                    hours=hours,
                    created_by=session.user.username,
                    comment=f"Wartung: {comment}",
                    starts_at=start,
                    regex=regex,
                )
            except fielderrors.FormError as exc:
                return silences_page(request, session, values=fields, error=exc, status_code=400)
            except BundleError as exc:
                return silences_page(
                    request, session, values=fields, error=str(exc), status_code=502
                )
            service.mirror_maintenance()
            note(request, session, "Wartung einplanen", f"{target.title} ({hours} h)")
            return redirect("/silences", "maintenance")

        return await run_in_threadpool(handle)

    return router
