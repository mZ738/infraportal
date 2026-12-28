"""Abos der Management-Summary (seit 3.68.0, docs/berichte.md).

Abo je Person, wöchentlich oder monatlich; E-Mail mit PDF-Anhang
und Link, Teams und Webhook nur Link und Ampel; ein Sachgebiet als Filter wie bei den übrigen
Abonnements.

- **Wann:** Wöchentlich am Tag und zur Uhrzeit der Wochenübersicht (``MONITORING_WEEKLY_DAY``,
  ``MONITORING_WEEKLY_TIME``) für die abgeschlossene Vorwoche, monatlich am Ersten zur selben
  Uhrzeit für den Vormonat. Scheitert der Versand, versucht das Portal es am selben Tag alle
  ``RETRY_MINUTES`` erneut; läuft es an dem Tag nicht, entfällt der Zeitraum (wie die
  Wochenübersicht).
- **Was:** genau die Summary, die der Besitzer im Portal sähe: nur Anwendungen, die er öffnen
  darf, und als Eingeschränkter nur seine Sachgebiete. Ohne Zugriff auf Berichte geht nichts raus.
- **Wohin:** an ein eigenes Ziel des Besitzers. Adressen und Tokens nennt keine Meldung.
"""

from __future__ import annotations

import asyncio
import html
import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from urllib.parse import quote

from .. import teamscope
from ..config import REPORTS_APP, Settings
from ..db import Database, from_db_timestamp, to_db_timestamp, utc_now
from ..jobs import JOB_REPORT_ABOS, record_job
from ..monitoring.receivers import KIND_EMAIL, KIND_TEAMS, KIND_TITLES
from ..reports import pdf
from ..reports.period import MONTH, Period, month_period, week_period
from ..reports.summary import Summary, build
from ..repository import ROLE_ADMIN
from ..shared import keep
from ..team_term import TERM
from ..teamrestrictions import restricted_sql
from .delivery import DeliveryError, post_json, recipients, send_email
from .digest import CHECK_SECONDS, RETRY_MINUTES, WEEKDAYS, slot_for
from .store import UserReceiverStore

logger = logging.getLogger(__name__)

CADENCE_WEEK, CADENCE_MONTH = "woche", "monat"
CADENCE_TITLES = {CADENCE_WEEK: "wöchentlich", CADENCE_MONTH: "monatlich"}
MAX_PER_USER = 20
SUMMARY_PATH = f"/{REPORTS_APP}/zusammenfassung"


class AboError(ValueError):
    def __init__(self, field_name: str, message: str) -> None:
        super().__init__(message)
        self.field = field_name


@dataclass(frozen=True)
class ReportAbo:
    id: int
    user_id: int
    receiver_id: int
    cadence: str
    team: str
    enabled: bool
    last_period: str
    last_attempt_at: datetime | None
    last_ok: bool
    last_result: str
    receiver_name: str = ""
    receiver_kind: str = ""

    @property
    def cadence_title(self) -> str:
        return CADENCE_TITLES.get(self.cadence, self.cadence)

    @property
    def kind_title(self) -> str:
        return KIND_TITLES.get(self.receiver_kind, self.receiver_kind)


_SELECT = (
    "SELECT a.*, r.name AS receiver_name, r.kind AS receiver_kind FROM report_subscriptions a"
    " JOIN user_receivers r ON r.id = a.user_receiver_id"
)


def _abo(row) -> ReportAbo:  # type: ignore[no-untyped-def]
    return ReportAbo(
        id=row["id"],
        user_id=row["user_id"],
        receiver_id=row["user_receiver_id"],
        cadence=row["cadence"],
        team=row["team"],
        enabled=bool(row["enabled"]),
        last_period=row["last_period"],
        last_attempt_at=from_db_timestamp(row["last_attempt_at"])
        if row["last_attempt_at"]
        else None,
        last_ok=bool(row["last_ok"]),
        last_result=row["last_result"],
        receiver_name=row["receiver_name"],
        receiver_kind=row["receiver_kind"],
    )


class ReportAboStore:
    def __init__(self, database: Database) -> None:
        self._db = database

    def for_user(self, user_id: int) -> list[ReportAbo]:
        with self._db.connect() as conn:
            rows = conn.execute(
                _SELECT + " WHERE a.user_id = ? ORDER BY a.cadence, a.team, a.id", (user_id,)
            ).fetchall()
        return [_abo(row) for row in rows]

    def everything(self) -> list[ReportAbo]:
        with self._db.connect() as conn:
            rows = conn.execute(_SELECT + " ORDER BY a.id").fetchall()
        return [_abo(row) for row in rows]

    def get_for(self, user_id: int, abo_id: int) -> ReportAbo | None:
        with self._db.connect() as conn:
            row = conn.execute(
                _SELECT + " WHERE a.id = ? AND a.user_id = ?", (abo_id, user_id)
            ).fetchone()
        return _abo(row) if row else None

    def add(self, user_id: int, receiver_id: int, cadence: str, team: str, now: datetime) -> int:
        team = " ".join(team.split())
        if cadence not in CADENCE_TITLES:
            raise AboError("cadence", "Bitte wöchentlich oder monatlich wählen.")
        if len(team) > 200:
            raise AboError("team", f"{TERM.one} zu lang.")
        with self._db.transaction() as conn:
            owner = conn.execute(
                "SELECT 1 FROM user_receivers WHERE id = ? AND user_id = ?", (receiver_id, user_id)
            ).fetchone()
            if owner is None:
                raise AboError("receiver", "Bitte eines der eigenen Ziele wählen.")
            count = conn.execute(
                "SELECT COUNT(*) FROM report_subscriptions WHERE user_id = ?", (user_id,)
            ).fetchone()[0]
            if count >= MAX_PER_USER:
                raise AboError("cadence", f"Höchstens {MAX_PER_USER} Abos je Benutzer.")
            cursor = conn.execute(
                "INSERT INTO report_subscriptions (user_id, user_receiver_id, cadence, team,"
                " created_at) VALUES (?, ?, ?, ?, ?)",
                (user_id, receiver_id, cadence, team, to_db_timestamp(now)),
            )
            return int(cursor.lastrowid or 0)

    def delete(self, user_id: int, abo_id: int) -> bool:
        with self._db.transaction() as conn:
            cursor = conn.execute(
                "DELETE FROM report_subscriptions WHERE id = ? AND user_id = ?", (abo_id, user_id)
            )
        return cursor.rowcount > 0

    def set_enabled(self, user_id: int, abo_id: int, enabled: bool) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE report_subscriptions SET enabled = ? WHERE id = ? AND user_id = ?",
                (int(enabled), abo_id, user_id),
            )

    def record(self, abo_id: int, *, period: str, ok: bool, result: str, now: datetime) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE report_subscriptions SET last_attempt_at = ?, last_ok = ?,"
                " last_result = ?, last_period = CASE WHEN ? THEN ? ELSE last_period END"
                " WHERE id = ?",
                (to_db_timestamp(now), int(ok), result[:300], int(ok), period, abo_id),
            )


def last_complete(cadence: str, today: date) -> Period:
    """Der zuletzt abgeschlossene Zeitraum: Vorwoche bzw. Vormonat."""
    if cadence == CADENCE_MONTH:
        last = today.replace(day=1) - timedelta(days=1)
        found = month_period(f"{last.year:04d}-{last.month:02d}", today)
    else:
        year, week, _ = (today - timedelta(days=7)).isocalendar()
        found = week_period(f"{year:04d}-W{week:02d}", today)
    if found is None:  # liegt immer in der Vergangenheit
        raise ValueError(f"Kein Zeitraum für {cadence} vor {today}")
    return found


@dataclass(frozen=True)
class Owner:
    username: str
    allowed: dict[str, tuple[str, str]]
    """Anwendungen, die er öffnen darf: Titel und volle Adresse."""
    teams: tuple[str, ...] | None
    """Sachgebiete eines Eingeschränkten; None = nicht eingeschränkt."""
    reports: bool
    """Darf die Berichte öffnen."""


Sender = Callable[[ReportAbo, Summary, str, bytes], None]
"""(Abo, Summary, Link, PDF) → versendet oder wirft DeliveryError."""


class ReportAboRunner:
    def __init__(
        self,
        database: Database,
        settings: Settings,
        *,
        user_receivers: UserReceiverStore,
        abos: ReportAboStore | None = None,
        send: Sender | None = None,
    ) -> None:
        self._db = database
        self.settings = settings
        self._receivers = user_receivers
        self.abos = abos or ReportAboStore(database)
        self._send = send
        self._lock = keep(database.path, "notifications.report_abos", threading.Lock)

    # -- wann --------------------------------------------------------------------------------

    def _local(self, now: datetime) -> datetime:
        return now.astimezone(self.settings.display_timezone)

    def due_period(self, cadence: str, now: datetime) -> Period | None:
        """Der Zeitraum, der jetzt fällig ist; None, wenn heute nicht der Tag ist oder die
        Uhrzeit noch nicht erreicht ist."""
        local = self._local(now)
        hour, minute = self.settings.monitoring.weekly_hour_minute
        if cadence == CADENCE_WEEK:
            slot = slot_for(local, self.settings.monitoring.weekly_weekday, hour, minute)
        else:
            slot = local.replace(day=1, hour=hour, minute=minute, second=0, microsecond=0)
        if local < slot or local.date() != slot.date():
            return None
        return last_complete(cadence, local.date())

    def schedule_text(self) -> str:
        config = self.settings.monitoring
        return (
            f"wöchentlich {WEEKDAYS[config.weekly_weekday]}, {config.weekly_time} Uhr;"
            f" monatlich am Ersten, {config.weekly_time} Uhr"
        )

    # -- wer ---------------------------------------------------------------------------------

    def owner(self, user_id: int) -> Owner | None:
        with self._db.connect() as conn:
            user = conn.execute(
                f"SELECT username, role, disabled_at, {restricted_sql('users')} AS restricted"  # noqa: S608 - fester Ausdruck
                " FROM users WHERE id = ?",
                (user_id,),
            ).fetchone()
            if user is None or user["disabled_at"] is not None:
                return None
            apps = {
                row["app"]
                for row in conn.execute(
                    "SELECT app FROM user_app_roles WHERE user_id = ?", (user_id,)
                )
            }
            teams = tuple(
                sorted(
                    row["team"]
                    for row in conn.execute(
                        "SELECT team FROM user_teams WHERE user_id = ?", (user_id,)
                    )
                )
            )
        admin = user["role"] == ROLE_ADMIN
        base = (self.settings.base_url or "").rstrip("/")
        allowed = {
            app.id: (app.title, f"{base}{app.path}/")
            for app in self.settings.apps
            if app.id != REPORTS_APP
            and self.settings.is_enabled(app.id)
            and (admin or app.id in apps)
        }
        restricted = bool(user["restricted"]) and not admin
        return Owner(
            username=user["username"],
            allowed=allowed,
            teams=teams if restricted else None,
            reports=self.settings.is_enabled(REPORTS_APP) and (admin or REPORTS_APP in apps),
        )

    # -- was ---------------------------------------------------------------------------------

    def summary(self, abo: ReportAbo, owner: Owner, period: Period) -> Summary:
        team = abo.team
        if owner.teams is not None:
            if team and team not in owner.teams:
                team = ""
            with teamscope.restricted(owner.teams):
                return build(self._db, period, owner.allowed, team)
        return build(self._db, period, owner.allowed, team)

    def link(self, summary: Summary) -> str:
        base = (self.settings.base_url or "").rstrip("/")
        team = f"&team={quote(summary.team)}" if summary.team else ""
        return f"{base}{SUMMARY_PATH}?{summary.period.query}{team}"

    def title(self, summary: Summary) -> str:
        team = f", {TERM.one} {summary.team}" if summary.team else ""
        return f"Management-Summary {self.settings.title}: {summary.period.title}{team}"

    def _deliver(self, abo: ReportAbo, summary: Summary, link: str, document: bytes) -> None:
        receiver = self._receivers.get_for(abo.user_id, abo.receiver_id)
        if receiver is None or not receiver.enabled:
            raise DeliveryError("Ziel fehlt oder ist aus")
        title = self.title(summary)
        if receiver.kind == KIND_EMAIL:
            send_email(
                self.settings.certificates.smtp,
                recipients(receiver.address),
                title,
                text_body(summary, link),
                html_body(summary, title, link),
                [(f"management-summary-{summary.period.key}.pdf", document)],
            )
            return
        try:
            url, token = self._receivers.secrets(receiver)
        except Exception as exc:  # SecretError: Schlüssel fehlt oder passt nicht
            raise DeliveryError(f"Adresse nicht lesbar ({type(exc).__name__})") from None
        if receiver.kind == KIND_TEAMS:
            post_json(url, teams_card(summary, title, link))
        else:
            post_json(url, webhook_payload(summary, title, link), token)

    def send(self, abo: ReportAbo, period: Period, now: datetime) -> tuple[bool, str]:
        owner = self.owner(abo.user_id)
        if owner is None:
            return False, "Besitzer fehlt oder ist gesperrt"
        if not owner.reports:
            return False, "kein Zugriff auf die Berichte"
        found = self.summary(abo, owner, period)
        link = self.link(found)
        created = self._local(now).strftime("%d.%m.%Y %H:%M")
        document = pdf.render(found, portal_title=self.settings.title, link=link, created=created)
        try:
            (self._send or self._deliver)(abo, found, link, document)
        except DeliveryError as exc:
            return False, str(exc)
        return True, f"{period.title} gesendet, Gesamt {found.light_title}"

    # -- Versand -----------------------------------------------------------------------------

    def run_due(self, now: datetime | None = None) -> str | None:
        """Versendet, was jetzt fällig ist; None, wenn nichts fällig ist."""
        now = now or utc_now()
        with self._lock:
            sent = failed = 0
            for abo in self.abos.everything():
                if not abo.enabled:
                    continue
                period = self.due_period(abo.cadence, now)
                if period is None or abo.last_period == period.key:
                    continue
                if (
                    abo.last_attempt_at is not None
                    and not abo.last_ok
                    and now - abo.last_attempt_at < timedelta(minutes=RETRY_MINUTES)
                ):
                    continue
                ok, result = self.send(abo, period, now)
                self.abos.record(abo.id, period=period.key, ok=ok, result=result, now=now)
                if ok:
                    sent += 1
                else:
                    failed += 1
                    logger.warning("Berichts-Abo %s: %s", abo.id, result)
            if not sent and not failed:
                return None
            text = f"{sent} gesendet, {failed} gescheitert"
            record_job(self._db, JOB_REPORT_ABOS, ok=not failed, summary=text)
            return text

    def send_now(self, abo: ReportAbo, now: datetime | None = None) -> tuple[bool, str]:
        """„Jetzt senden“: der zuletzt abgeschlossene Zeitraum, ohne den Takt zu berühren."""
        now = now or utc_now()
        period = last_complete(abo.cadence, self._local(now).date())
        ok, result = self.send(abo, period, now)
        self.abos.record(abo.id, period="", ok=ok, result=f"Jetzt gesendet: {result}", now=now)
        return ok, result


async def run_report_abo_scheduler(runner: ReportAboRunner) -> None:
    """Prüft jede Minute, ob ein Abo fällig ist."""
    while True:
        try:
            await asyncio.to_thread(runner.run_due)
        except Exception:  # ein Fehler darf den Takt nicht beenden
            logger.exception("Berichts-Abos fehlgeschlagen")
        await asyncio.sleep(CHECK_SECONDS)


# --- Nachrichten -------------------------------------------------------------------------------


def text_body(summary: Summary, link: str) -> str:
    lines = [
        f"Gesamt: {summary.light_title}. {summary.headline}",
        "",
    ]
    for area in summary.areas:
        value = f" · {area.figure}" if area.figure else ""
        lines.append(f"{area.title}: {area.light_title}{value}")
        lines += [f"  - {sentence}" for sentence in area.sentences]
    lines += ["", *summary.notes]
    if link:
        lines += ["", f"Im Portal: {link}"]
    lines.append("Die Summary hängt als PDF an.")
    return "\n".join(lines)


_HTML_COLORS = {"ok": "#1d6b37", "beobachten": "#7a5200", "handeln": "#9a3a00", "ohne": "#4b5563"}


def html_body(summary: Summary, title: str, link: str) -> str:
    def light(value: str, text: str) -> str:
        color = _HTML_COLORS[value]
        return f'<strong style="color:{color}">● {html.escape(text)}</strong>'

    parts = [
        f"<h2>{html.escape(title)}</h2>",
        f"<p>Gesamt: {light(summary.light, summary.light_title)}. "
        f"{html.escape(summary.headline)}</p>",
    ]
    for area in summary.areas:
        value = f" · {html.escape(area.figure)}" if area.figure else ""
        items = "".join(f"<li>{html.escape(s)}</li>" for s in area.sentences)
        parts.append(
            f"<h3>{html.escape(area.title)}: {light(area.light, area.light_title)}{value}</h3>"
            f"<ul>{items}</ul>"
        )
    parts += [f"<p><small>{html.escape(note)}</small></p>" for note in summary.notes]
    if link:
        parts.append(f'<p><a href="{html.escape(link)}">Im Portal ansehen</a></p>')
    parts.append("<p><small>Die Summary hängt als PDF an.</small></p>")
    return "\n".join(parts)


def teams_card(summary: Summary, title: str, link: str) -> dict[str, object]:
    """Teams bekommt nur Ampel und Link: kein PDF, keine Sätze."""
    facts = [{"title": "Gesamt", "value": summary.light_title}] + [
        {"title": area.title, "value": area.light_title} for area in summary.areas
    ]
    body: list[dict[str, object]] = [
        {"type": "TextBlock", "text": title, "weight": "Bolder", "size": "Medium", "wrap": True},
        {"type": "FactSet", "facts": facts},
    ]
    card: dict[str, object] = {
        "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
        "type": "AdaptiveCard",
        "version": "1.4",
        "body": body,
        "msteams": {"width": "Full"},
    }
    if link:
        card["actions"] = [{"type": "Action.OpenUrl", "title": "Im Portal ansehen", "url": link}]
    return {
        "type": "message",
        "attachments": [
            {"contentType": "application/vnd.microsoft.card.adaptive", "content": card}
        ],
    }


def webhook_payload(summary: Summary, title: str, link: str) -> dict[str, object]:
    return {
        "version": "1",
        "type": "portal.report",
        "period": summary.period.key,
        "kind": "month" if summary.period.kind == MONTH else "week",
        "team": summary.team,
        "title": title,
        "light": summary.light,
        "areas": [
            {"area": area.app, "title": area.title, "light": area.light} for area in summary.areas
        ],
        "link": link,
    }
