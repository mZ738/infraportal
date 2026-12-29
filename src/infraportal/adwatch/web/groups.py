"""AD-Gruppen-Wächter: Übersicht, Gruppen, Export und Prüfung."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from ... import csvexport
from ...alertnotes import CLEARED, AlertNote, NotClearableError
from ...clearmark import clean_reason
from ...config import ADWATCH_APP
from ...db import utc_now
from ...fielderrors import FormError
from ...jobs import JOB_ADWATCH, last_runs
from ...repository import Session
from ...team_term import TERM
from ...teams import check_team
from ...ui.kit import SessionDep, can_write, page_context, posted, require_write
from ..accounts import DISABLED, IDLE, SYNC_DAYS, UNKNOWN, account_state
from ..repository import ADDED, REMOVED, WatchedGroup
from .common import _FLASH, DAYS, DEFAULT_DAYS, MAX_SHOWN, PREFIX, _days
from .context import AdwatchContext


def create_router(ctx: AdwatchContext) -> APIRouter:
    settings = ctx.settings
    database = ctx.database
    config = ctx.config
    repository = ctx.repository
    sync = ctx.sync
    templates = ctx.templates
    log = ctx.log
    alert_notes = ctx.alert_notes

    router = APIRouter()

    def group_named(domain: str, name: str) -> WatchedGroup | None:
        wanted = (domain.strip().casefold(), name.strip().casefold())
        return next(
            (g for g in repository.groups() if (g.domain.casefold(), g.name.casefold()) == wanted),
            None,
        )

    def mark(request: Request, session: Session, group: WatchedGroup, raw: str) -> AlertNote:
        """Klärt bis zur jüngsten Änderung im Fenster der Warnung."""
        now = utc_now()
        found = repository.open_changes(now - timedelta(hours=config.alert_hours)).get(group.id)
        if found is None:
            raise NotClearableError("An dieser Gruppe gibt es keine Änderung mehr zu klären")
        until, reason = found[1], clean_reason(raw)
        repository.mark_cleared(group.id, until, by=session.user.username, now=now, reason=reason)
        log(
            request,
            session,
            "AD-Gruppe: Änderungen als geklärt markieren",
            f"{group.label}, bis {until:%d.%m.%Y %H:%M} UTC",
        )
        return AlertNote(
            CLEARED,
            session.user.username,
            alertname="AdGruppeGeaendert",
            match={"domain": group.domain, "group": group.name},
            reason=reason,
        )

    def from_alert(
        request: Request, session: Session, labels: Mapping[str, str], reason: str
    ) -> AlertNote:
        """Seit 5.0.0: dasselbe aus der Alarmliste, die Gruppe steht in den Labels."""
        group = group_named(labels.get("domain", ""), labels.get("group", ""))
        if group is None:
            raise NotClearableError("Die Gruppe wird nicht mehr überwacht")
        return mark(request, session, group, reason)

    if alert_notes is not None:
        alert_notes.offer("AdGruppeGeaendert", settings.app(ADWATCH_APP), from_alert)

    @router.get("/", response_class=HTMLResponse)
    def index(request: Request, session: SessionDep) -> Response:
        """Die Gruppen mit Zahlen für alle; die Änderungen mit Namen nur für „Benutzer“."""
        days = _days(request.query_params.get("days"))
        since = utc_now() - timedelta(days=days)
        names = can_write(request)
        changes = repository.changes(since, limit=MAX_SHOWN + 1) if names else []
        counts = repository.change_counts(since)
        # Seit 3.63.0: was die Warnung gerade zählt und was als geklärt markiert ist.
        window = utc_now() - timedelta(hours=config.alert_hours)
        marks = {k: m for k, m in repository.cleared().items() if m.until >= window}
        return templates.TemplateResponse(
            request,
            "index.html",
            {
                **page_context(request, session, _FLASH),
                "groups": repository.groups(),
                "counts": counts,
                "total_added": sum(added for added, _ in counts.values()),
                "total_removed": sum(removed for _, removed in counts.values()),
                "changes": changes[:MAX_SHOWN],
                "more_changes": len(changes) > MAX_SHOWN,
                "days": days,
                "day_choices": DAYS,
                "last_run": last_runs(database).get(JOB_ADWATCH),
                "running": sync is not None and sync.running,
                "interval_minutes": config.interval_minutes,
                "nested": config.nested,
                "kinds": {"added": ADDED, "removed": REMOVED},
                "alert": config.alert,
                "alert_hours": config.alert_hours,
                "open_changes": repository.open_changes(window) if config.alert else {},
                "marks": marks,
            },
        )

    @router.post("/geklaert")
    async def clear(request: Request, session: SessionDep) -> Response:
        """Seit 3.63.0: die Änderungen einer Gruppe als geklärt markieren oder wieder öffnen.

        Geklärt gilt bis zur jüngsten Änderung im Fenster der Warnung; eine spätere Änderung
        meldet sich wieder. Die Listen der Anwendung zeigen weiter alles.
        """
        require_write(request)
        fields = await posted(request, session, "domain", "group", "reason", "reopen")

        def handle() -> Response:
            group = group_named(fields["domain"], fields["group"])
            if group is None:
                raise StarletteHTTPException(status_code=404)
            if fields["reopen"] == "1":
                outcome = "nothing"
                if repository.reopen(group.id):
                    log(request, session, "AD-Gruppe: Änderungen wieder öffnen", group.label)
                    outcome = "reopened"
                return RedirectResponse(f"{PREFIX}/?msg={outcome}", status_code=303)
            try:
                hint = mark(request, session, group, fields["reason"])
            except NotClearableError:
                return RedirectResponse(f"{PREFIX}/?msg=nothing", status_code=303)
            if alert_notes is not None:
                alert_notes.announce(hint)
            return RedirectResponse(f"{PREFIX}/?msg=cleared", status_code=303)

        return await run_in_threadpool(handle)

    @router.get("/gruppen/{group_id}", response_class=HTMLResponse)
    def group_page(request: Request, session: SessionDep, group_id: int) -> Response:
        """Mitglieder und Änderungen einer Gruppe; zeigt Namen, daher nur für „Benutzer“."""
        require_write(request)
        group = repository.group(group_id)
        if group is None:
            raise StarletteHTTPException(status_code=404)
        days = _days(request.query_params.get("days"))
        log(request, session, "AD-Gruppenmitglieder ansehen", group.label)
        return group_response(request, session, group, days)

    def group_response(
        request: Request,
        session: Session,
        group: WatchedGroup,
        days: int,
        *,
        team: str | None = None,
        error: FormError | None = None,
    ) -> Response:
        today = utc_now().astimezone(settings.display_timezone).date()
        members = [
            (user, account_state(user, config.idle_days, today))
            for user in repository.members(group.id)
        ]
        choices = {
            DISABLED: "deaktiviert",
            IDLE: f"über {config.idle_days} Tage nicht angemeldet",
            UNKNOWN: "unbekannt",
        }
        wanted = request.query_params.get("konto", "")
        wanted = wanted if wanted in choices else ""
        return templates.TemplateResponse(
            request,
            "group.html",
            {
                **page_context(request, session, _FLASH),
                "group": group,
                "members": [(user, state) for user, state in members if state.matches(wanted)],
                "total": len(members),
                "account_filter": wanted,
                "account_choices": [
                    (key, title, sum(state.matches(key) for _, state in members))
                    for key, title in choices.items()
                ],
                "idle_title": choices[IDLE],
                "sync_days": SYNC_DAYS,
                "changes": repository.changes(utc_now() - timedelta(days=days), group.id),
                "days": days,
                "day_choices": DAYS,
                "kinds": {"added": ADDED, "removed": REMOVED},
                "team_value": group.team if team is None else team,
                "error": error,
            },
            status_code=400 if error else 200,
        )

    @router.post("/gruppen/{group_id}/team", response_class=HTMLResponse)
    async def set_team(request: Request, session: SessionDep, group_id: int) -> Response:
        """Sachgebiet der Gruppe (seit 3.45.0, Pflicht): bestimmt, wer sie sieht, wenn Benutzer
        auf Sachgebiete eingeschränkt sind."""
        require_write(request)
        fields = await posted(request, session, "team")

        def handle() -> Response:
            group = repository.group(group_id)
            if group is None:
                raise StarletteHTTPException(status_code=404)
            try:
                team = check_team(fields["team"])
            except ValueError as exc:
                error = FormError.one("team", str(exc))
                return group_response(
                    request, session, group, DEFAULT_DAYS, team=fields["team"], error=error
                )
            repository.set_team(group.id, team)
            log(request, session, f"AD-Gruppe: {TERM.one} setzen", f"{group.label}: {team}")
            return RedirectResponse(f"{PREFIX}/gruppen/{group.id}?msg=team_saved", status_code=303)

        return await run_in_threadpool(handle)

    @router.get("/changes.csv")
    def export(request: Request, session: SessionDep) -> Response:
        """Die Änderungen des gewählten Zeitraums mit Namen; nur für „Benutzer“."""
        require_write(request)
        days = _days(request.query_params.get("days"))
        rows = repository.changes(utc_now() - timedelta(days=days), limit=100_000)
        log(
            request, session, "AD-Gruppenänderungen exportieren", f"{len(rows)} Zeilen, {days} Tage"
        )
        zone = settings.display_timezone
        return csvexport.response(
            f"ad-gruppen-aenderungen-{days}-tage.csv",
            ["Zeitpunkt", "Domäne", "Gruppe", "Änderung", "Konto", "Name", "Geerbt über"],
            [
                (
                    change.at.astimezone(zone).strftime("%d.%m.%Y %H:%M"),
                    change.domain,
                    change.group,
                    change.title,
                    change.sam,
                    change.display_name,
                    change.via,
                )
                for change in rows
            ],
        )

    @router.post("/pruefen")
    async def check(request: Request, session: SessionDep) -> Response:
        """Startet die Prüfung im Hintergrund; das Ergebnis zeigt die Seite beim nächsten Laden.

        Bis 3.71.0 wartete die Anfrage auf den ganzen Lauf, bei vielen Gruppen Minuten; ein
        Proxy brach dann ab, die Prüfung lief weiter."""
        require_write(request)
        await posted(request, session)
        if sync is None:
            raise StarletteHTTPException(status_code=409)
        started = sync.start_background()
        await run_in_threadpool(
            log, request, session, "AD-Gruppen prüfen", "gestartet" if started else "läuft schon"
        )
        return RedirectResponse(
            f"{PREFIX}/?msg={'started' if started else 'busy'}", status_code=303
        )

    return router
