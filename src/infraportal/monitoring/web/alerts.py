"""Monitoring: Alarmliste; einen Alarm quittieren, annehmen oder abgeben.

Aus ``web.py`` herausgelöst (seit 3.63.0). Quittieren legt eine Stummschaltung genau für
diesen Alarm an. „Ich kümmere mich“ merkt sich nur, wer sich des Alarms angenommen hat: Der
Alarm bleibt offen und erinnert weiter. Beides geht als Hinweis an die Ziele des Alarms
(``hints.py``).

Seit 5.0.0 mit Filter in der Adresse (``alertfilter.py``) und Haken je Zeile; die Aktionen über
mehrere Alarme stehen in ``alerts_bulk.py``, das bei einem Eingabefehler dieselbe Seite zeigt.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import timedelta

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response
from starlette.concurrency import run_in_threadpool

from ...alertnotes import ACKED, CLAIMED, RELEASED, AlertNote
from ...db import utc_now
from ...repository import Session
from ...ui.kit import SessionDep, posted, require_write
from ..alertfilter import CLAIMS, SHOW_ALL, AlertFilter, apply, choices
from ..alertmanager import Alert, BundleError
from ..correlation import AlertGroup, group
from ..hints import ClaimStore
from ..rules import PARENT_DOWN
from ..texts import BULK_DONE
from .context import MonitoringContext

# Quittieren: Dauer in Stunden, seit 3.12.0 auch 14 und 30 Tage und „unbegrenzt“ (Wert 0, nur mit
# Grund). Der Alertmanager kennt kein „ohne Ende“: unbegrenzt sind zehn Jahre.
ACK_HOURS = (1, 4, 8, 24, 72, 168, 336, 720)
ACK_FOREVER = 0
FOREVER_HOURS = 24 * 365 * 10
MAX_ALERTS = 100
"""So viele Alarme bearbeitet eine Aktion höchstens. Je Alarm geht ein Aufruf an den
Alertmanager oder eine Auswertung der Anwendung (Klären), dazu ein Eintrag im Protokoll: Mit 100
bleibt die Antwort im Bereich weniger Sekunden, und ein Versehen bleibt überschaubar."""


def parse_hours(raw: str) -> int:
    """Dauer einer Quittierung aus der Auswahl; ``ValueError`` bei allem anderen."""
    hours = int(raw)
    if hours not in (*ACK_HOURS, ACK_FOREVER):
        raise ValueError
    return hours


def length_title(hours: int) -> str:
    return "unbegrenzt" if hours == ACK_FOREVER else f"{hours} h"


def page_renderer(ctx: MonitoringContext) -> Callable[..., Response]:
    """Die Alarmliste als Funktion; ``alerts_bulk.py`` zeigt sie nach einem Eingabefehler mit
    den gesetzten Haken und dem Grund."""

    def alerts_page(
        request: Request,
        session: Session,
        wanted: AlertFilter,
        *,
        chosen: frozenset[str] = frozenset(),
        values: Mapping[str, str] | None = None,
        problem: str = "",
        flash: Mapping[str, object] | None = None,
        status_code: int = 200,
    ) -> Response:
        # Seit 3.55.0 nur offene Alarme; die quittierten stehen unter /acknowledged.
        everything, error = ctx.load_alerts()
        alerts = [a for a in everything if not a.acknowledged]
        # Seit 3.67.0 stehen Folgealarme unter ihrer Ursache; „alle“ zeigt sie flach.
        # Der Hilfsalarm der Kette (ohne Stufe) stand bis 3.66.x als „none“ in der Liste.
        flat = [AlertGroup(a) for a in alerts if a.name != PARENT_DOWN]
        groups = flat if wanted.show == SHOW_ALL else group(alerts)
        rows = apply(groups, wanted, session.user.username)
        return ctx.render(
            request,
            "alerts.html",
            session,
            rows=rows,
            total=len(groups),
            hidden=sum(len(row.followers) for row in rows),
            acknowledged=len(everything) - len(alerts),
            error=error,
            filter=wanted,
            choices=choices(alerts, wanted),
            claims=CLAIMS,
            page="/",
            can_clear=any(ctx.notes.can_clear(session, r.alert.name) for r in rows if r.direct),
            chosen=chosen,
            values=values or {"comment": "", "hours": "24"},
            problem=problem,
            ack_hours=ACK_HOURS,
            ack_forever=ACK_FOREVER,
            max_alerts=MAX_ALERTS,
            status_code=status_code,
            **(flash or {}),
        )

    return alerts_page


def bulk_flash(msg: str, raw: str) -> dict[str, object]:
    """Meldung nach einer Aktion über mehrere Alarme, mit ihrer Zahl aus der Adresse."""
    texts = BULK_DONE.get(msg)
    if texts is None or not (raw.isascii() and raw.isdigit() and 0 < int(raw[:4]) <= MAX_ALERTS):
        return {}
    text = texts[0] if raw == "1" else texts[1].format(int(raw))
    return {"flash": ("success", text)}


def create_router(ctx: MonitoringContext) -> APIRouter:
    router = APIRouter()
    show_page = page_renderer(ctx)
    client, notes, claims = ctx.client, ctx.notes, ClaimStore(ctx.database)
    redirect, note = ctx.redirect, ctx.note
    require_bundle, clean_comment = ctx.require_bundle, ctx.clean_comment

    @router.get("/", response_class=HTMLResponse)
    def alerts_page(request: Request, session: SessionDep, msg: str = "", n: str = "") -> Response:
        wanted = AlertFilter.read(request.query_params)
        return show_page(request, session, wanted, flash=bulk_flash(msg, n))

    def find(fingerprint: str) -> Alert | None:
        return next((a for a in client.alerts() if a.fingerprint == fingerprint), None)

    @router.post("/alerts/{fingerprint}/ack", response_class=HTMLResponse)
    async def acknowledge(request: Request, fingerprint: str, session: SessionDep) -> Response:
        require_write(request)
        fields = await posted(request, session, "hours", "comment", "filter")
        require_bundle()
        back = AlertFilter.from_query(fields["filter"]).path("/")

        def handle() -> Response:
            try:
                hours = parse_hours(fields["hours"])
                comment = clean_comment(fields["comment"])
            except ValueError:
                return redirect(back, "ack_failed")
            forever = hours == ACK_FOREVER
            if forever and not comment:
                # Wer einen Alarm für immer abstellt, sagt warum.
                return redirect(back, "ack_reason")
            reason = comment
            comment = comment or "Quittiert im Portal"
            length = length_title(hours)
            hours = FOREVER_HOURS if forever else hours
            user = session.user.username
            now = utc_now()
            try:
                found = find(fingerprint)
                if found is None:
                    return redirect(back, "ack_failed")
                client.create_silence(
                    found.labels, hours=hours, created_by=user, comment=comment, starts_at=now
                )
            except BundleError:
                return redirect(back, "ack_failed")
            note(request, session, "Alarm quittieren", f"{found.summary} ({length})")
            notes.announce(
                AlertNote(
                    ACKED,
                    user,
                    fingerprint=fingerprint,
                    reason=reason,
                    until=None if forever else now + timedelta(hours=hours),
                    forever=forever,
                )
            )
            return redirect(back, "acked")

        return await run_in_threadpool(handle)

    @router.post("/alerts/{fingerprint}/claim", response_class=HTMLResponse)
    async def claim(request: Request, fingerprint: str, session: SessionDep) -> Response:
        """„Ich kümmere mich“, „Übernehmen“ und „Abgeben“ (seit 3.63.0)."""
        require_write(request)
        fields = await posted(request, session, "release", "back", "filter")
        require_bundle()
        page = "/acknowledged" if fields["back"] == "acknowledged" else "/"
        back = AlertFilter.from_query(fields["filter"]).path(page)

        def handle() -> Response:
            try:
                found = find(fingerprint)
            except BundleError:
                found = None
            if found is None:
                return redirect(back, "claim_failed")
            user = session.user.username
            current = claims.get(fingerprint)
            if fields["release"] == "1":
                # Abgeben kann nur, wer den Alarm hat; alle anderen übernehmen.
                if current is None or current.username != user:
                    return redirect(back, "claim_failed")
                claims.release(fingerprint)
                note(request, session, "Alarm abgeben", found.summary)
                notes.announce(AlertNote(RELEASED, user, fingerprint=fingerprint))
                return redirect(back, "released")
            if current is not None and current.username == user:
                return redirect(back, "claimed")
            claims.claim(fingerprint, user, utc_now())
            previous = current.username if current else ""
            target = found.summary + (f" (übernommen von {previous})" if previous else "")
            note(request, session, "Alarm annehmen", target)
            notes.announce(AlertNote(CLAIMED, user, fingerprint=fingerprint, previous=previous))
            return redirect(back, "claimed")

        return await run_in_threadpool(handle)

    return router
