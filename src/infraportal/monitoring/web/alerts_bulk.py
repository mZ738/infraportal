"""Monitoring: mehrere Alarme auf einmal quittieren, annehmen, abgeben oder klären (seit 5.0.0).

Ein Weg für alle vier Aktionen: Die Alarmliste wird einmal gelesen, danach läuft jeder gewählte
Alarm für sich. Was nicht geht (schon beendet, fehlende Rolle, Alertmanager antwortet nicht),
bleibt offen und steht mit Grund auf der Ergebnisseite; die übrigen laufen weiter. Gelingt alles,
geht es mit einer Meldung zurück zur Liste.

Je Alarm steht ein Eintrag im Änderungsprotokoll wie bei einer einzelnen Aktion. Die Ziele
bekommen **einen** Hinweis je Aktion (``hints.HintService.announce``).

Wer einen Alarm annimmt, den schon jemand anderes hat, sieht vorher, wen es betrifft; bestätigt
wird genau dieser Stand.
"""

from __future__ import annotations

import hashlib
import logging
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from ... import people
from ...alertnotes import ACKED, CLAIMED, RELEASED, AlertNote, NotClearableError
from ...db import utc_now
from ...repository import Session
from ...security import tokens_equal
from ...ui.kit import SessionDep, database_busy, form_str, require_write
from ..alertfilter import AlertFilter
from ..alertmanager import Alert, BundleError
from ..hints import ClaimStore, matching
from ..rules import PARENT_DOWN
from .alerts import (
    ACK_FOREVER,
    FOREVER_HOURS,
    MAX_ALERTS,
    length_title,
    page_renderer,
    parse_hours,
)
from .context import MonitoringContext

logger = logging.getLogger(__name__)

ACK, CLAIM, RELEASE, CLEAR = "ack", "claim", "release", "clear"
DONE_TITLES = {
    ACK: "quittiert",
    CLAIM: "angenommen",
    RELEASE: "abgegeben",
    CLEAR: "als geklärt markiert",
}
MAX_SECONDS = 30
"""Danach beginnt kein weiterer Alarm mehr. Antwortet der Alertmanager gar nicht, wartet jeder
Aufruf bis zu seinem Zeitlimit; ohne Grenze liefe die Anfrage in das Zeitlimit des Webservers."""
MAX_NAME = 80
"""Gekürzter Alarmtext am Haken, damit die Ergebnisseite auch einen beendeten Alarm nennen kann."""
_MAX_FIELDS = 5000


Step = Callable[[Alert], AlertNote]
"""Bearbeitet einen Alarm und liefert seinen Hinweis; sonst eine Ausnahme mit dem Grund."""


class Skipped(Exception):  # noqa: N818 - kein Fehler, sondern „bleibt, wie es ist“
    """Dieser Alarm bleibt unverändert; der Text sagt, warum."""


@dataclass(frozen=True)
class Posted:
    action: str
    comment: str
    hours: str
    filter: AlertFilter
    chosen: dict[str, str]
    """Fingerabdruck → gekürzter Text des Alarms, in der Reihenfolge der Liste."""
    confirmed: str
    """Antwort auf „schon in Arbeit bei …“: ``take`` oder ``free``, sonst leer."""
    seen: frozenset[str]
    """Alarme mit der Person, die beim Bestätigen dastand (:func:`holder_mark`)."""


@dataclass
class Outcome:
    done: list[Alert] = field(default_factory=list)
    failed: list[tuple[str, str, str]] = field(default_factory=list)
    """(Alarm, Server, Grund)."""
    notes: list[AlertNote] = field(default_factory=list)


def holder_mark(fingerprint: str, username: str) -> str:
    """Kurze Kennung für „dieser Alarm ist bei dieser Person“."""
    return hashlib.sha256(f"{fingerprint}\x1f{username}".encode()).hexdigest()[:16]


def parse_choice(raw: str) -> tuple[str, str] | None:
    """Wert eines Hakens: ``Fingerabdruck|Text``."""
    fingerprint, _, name = raw.partition("|")
    if not (0 < len(fingerprint) <= 64 and fingerprint.isascii() and fingerprint.isalnum()):
        return None
    return fingerprint, " ".join(name.split())[:MAX_NAME]


async def read(request: Request, session: Session) -> Posted:
    """Formular der Leiste oder der Rückfrage nach geprüftem CSRF-Token."""
    async with request.form(max_files=0, max_fields=_MAX_FIELDS) as form:
        if not tokens_equal(form_str(form.get("csrf_token")), session.csrf_token):
            raise StarletteHTTPException(status_code=403)
        chosen: dict[str, str] = {}
        for raw in form.getlist("id"):
            if found := parse_choice(form_str(raw)):
                chosen.setdefault(*found)
        return Posted(
            action=form_str(form.get("action")),
            comment=form_str(form.get("comment")),
            hours=form_str(form.get("hours")),
            filter=AlertFilter.from_query(form_str(form.get("filter"))),
            chosen=chosen,
            confirmed=form_str(form.get("confirmed")),
            seen=frozenset(form_str(raw) for raw in form.getlist("seen")),
        )


def create_router(ctx: MonitoringContext) -> APIRouter:
    router = APIRouter()
    claims = ClaimStore(ctx.database)
    show_list = page_renderer(ctx)
    client, note = ctx.client, ctx.note
    person = people.names(ctx.database).text

    def acknowledge(request: Request, session: Session, comment: str, hours: int) -> Step:
        forever, user, now = hours == ACK_FOREVER, session.user.username, utc_now()
        length = FOREVER_HOURS if forever else hours

        def step(alert: Alert) -> AlertNote:
            if alert.acknowledged:
                raise Skipped("Inzwischen schon quittiert oder in Wartung")
            client.create_silence(
                alert.labels,
                hours=length,
                created_by=user,
                comment=comment or "Quittiert im Portal",
                starts_at=now,
            )
            target = f"{alert.summary} ({length_title(hours)})"
            note(request, session, "Alarm quittieren", target)
            return AlertNote(
                ACKED,
                user,
                fingerprint=alert.fingerprint,
                reason=comment,
                until=None if forever else now + timedelta(hours=hours),
                forever=forever,
            )

        return step

    def claim(request: Request, session: Session, posted: Posted) -> Step:
        user, now = session.user.username, utc_now()

        def step(alert: Alert) -> AlertNote:
            current = claims.get(alert.fingerprint)
            previous = current.username if current else ""
            if previous == user:
                raise Skipped("Schon in Arbeit bei dir")
            if previous and (
                posted.confirmed != "take"
                or holder_mark(alert.fingerprint, previous) not in posted.seen
            ):
                raise Skipped(f"In Arbeit bei {person(previous)}, nicht übernommen")
            claims.claim(alert.fingerprint, user, now)
            target = alert.summary + (f" (übernommen von {previous})" if previous else "")
            note(request, session, "Alarm annehmen", target)
            return AlertNote(CLAIMED, user, fingerprint=alert.fingerprint, previous=previous)

        return step

    def release(request: Request, session: Session) -> Step:
        user = session.user.username

        def step(alert: Alert) -> AlertNote:
            current = claims.get(alert.fingerprint)
            if current is None:
                raise Skipped("Es kümmert sich niemand darum")
            if current.username != user:
                raise Skipped(f"In Arbeit bei {person(current.username)}, nicht bei dir")
            claims.release(alert.fingerprint)
            note(request, session, "Alarm abgeben", alert.summary)
            return AlertNote(RELEASED, user, fingerprint=alert.fingerprint)

        return step

    def clear(request: Request, session: Session, reason: str) -> Step:
        cleared: list[AlertNote] = []

        def step(alert: Alert) -> AlertNote:
            # Warnung und kritisch derselben Sache sind ein Befund: Der zweite Alarm ist mit dem
            # ersten schon geklärt.
            for earlier in cleared:
                if matching([alert], earlier):
                    return earlier
            hint = ctx.notes.clear(request, session, alert.name, alert.labels, reason)
            cleared.append(hint)
            return hint

        return step

    def run(posted: Posted, known: dict[str, Alert], step: Step) -> Outcome:
        """Jeder Alarm für sich; ein Fehler hält die übrigen nicht auf."""
        outcome = Outcome()
        end = time.monotonic() + MAX_SECONDS
        for fingerprint, name in posted.chosen.items():
            alert = known.get(fingerprint)
            if alert is None:
                outcome.failed.append((name or fingerprint, "", "Nicht mehr aktiv"))
                continue
            try:
                if time.monotonic() > end:
                    raise Skipped(f"Nicht mehr versucht, nach {MAX_SECONDS} Sekunden abgebrochen")
                hint = step(alert)
            except (Skipped, NotClearableError, BundleError) as exc:
                reason = str(exc)
            except sqlite3.OperationalError as exc:
                logger.warning("Aktion über mehrere Alarme: %s", type(exc).__name__)
                reason = "Datenbank gerade belegt" if database_busy(exc) else "Datenbankfehler"
            except Exception as exc:
                # Auch ein unerwarteter Fehler darf die schon erledigten nicht verschweigen.
                logger.exception("Aktion über mehrere Alarme")
                reason = f"Unerwarteter Fehler ({type(exc).__name__})"
            else:
                outcome.done.append(alert)
                if hint not in outcome.notes:
                    outcome.notes.append(hint)
                continue
            outcome.failed.append((alert.summary, alert.labels.get("server", ""), reason))
        return outcome

    @router.post("/alerts/bulk", response_class=HTMLResponse)
    async def bulk(request: Request, session: SessionDep) -> Response:
        """Eine Aktion für alle angekreuzten Alarme."""
        require_write(request)
        posted = await read(request, session)
        ctx.require_bundle()

        def again(problem: str) -> Response:
            """Die Liste mit Haken, Grund und Dauer, wie sie abgeschickt wurden."""
            return show_list(
                request,
                session,
                posted.filter,
                chosen=frozenset(posted.chosen),
                values={"comment": posted.comment, "hours": posted.hours or "24"},
                problem=problem,
                status_code=400,
            )

        def handle() -> Response:
            if posted.action not in DONE_TITLES:
                return again("Bitte eine Aktion wählen.")
            if not posted.chosen:
                return again("Bitte mindestens einen Alarm ankreuzen.")
            if len(posted.chosen) > MAX_ALERTS:
                return again(
                    f"Höchstens {MAX_ALERTS} Alarme auf einmal, angekreuzt sind"
                    f" {len(posted.chosen)}. Es ist nichts geändert."
                )
            try:
                comment = ctx.clean_comment(posted.comment)
            except ValueError as exc:
                return again(f"Grund: {exc}")
            if posted.action == ACK:
                try:
                    hours = parse_hours(posted.hours)
                except ValueError:
                    return again("Bitte eine Dauer aus der Liste wählen.")
                if hours == ACK_FOREVER and not comment:
                    return again("Unbegrenzt quittieren geht nur mit einem Grund.")
                step = acknowledge(request, session, comment, hours)
            elif posted.action == CLAIM:
                step = claim(request, session, posted)
            elif posted.action == RELEASE:
                step = release(request, session)
            else:
                step = clear(request, session, comment)

            alerts, error = ctx.load_alerts()
            if error:
                return again(f"Es ist nichts geändert: {error}")
            known = {a.fingerprint: a for a in alerts if a.name != PARENT_DOWN}
            if posted.action == CLAIM and not posted.confirmed:
                user = session.user.username
                picked = [known[f] for f in posted.chosen if f in known]
                taken = [a for a in picked if a.claimed_by not in ("", user)]
                free = sum(not a.claimed_by for a in picked)
                if taken:
                    return ctx.render(
                        request,
                        "alerts_takeover.html",
                        session,
                        taken=taken,
                        free=free,
                        posted=posted,
                        marks=[holder_mark(a.fingerprint, a.claimed_by) for a in taken],
                        back=posted.filter.path("/"),
                    )

            outcome = run(posted, known, step)
            ctx.hints.announce(outcome.notes, alerts)
            back = posted.filter.path("/")
            if not outcome.failed:
                joiner = "&" if "?" in back else "?"
                return ctx.redirect(f"{back}{joiner}n={len(outcome.done)}", f"bulk_{posted.action}")
            return ctx.render(
                request,
                "alerts_result.html",
                session,
                outcome=outcome,
                total=len(posted.chosen),
                done_title=DONE_TITLES[posted.action],
                back=back,
            )

        return await run_in_threadpool(handle)

    return router
