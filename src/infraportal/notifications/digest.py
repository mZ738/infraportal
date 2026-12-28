"""Takt und Protokoll der Wochenübersicht (seit 3.44.0, docs/benachrichtigungen.md).

Einmal je Woche, am eingestellten Tag ab der eingestellten Uhrzeit (Zeitzone des Portals), bekommt
jedes Ziel mit mindestens einem Abonnement „wöchentlich“ **eine** Nachricht. Scheitert der Versand,
versucht das Portal es am selben Tag alle ``RETRY_MINUTES`` erneut. Ohne Inhalt geht nichts raus;
das Protokoll hält es trotzdem fest. Läuft das Portal an dem Tag gar nicht, entfällt die Woche.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta

from ..config import Settings
from ..db import Database, from_db_timestamp, to_db_timestamp, utc_now
from ..jobs import JOB_WEEKLY, record_job
from ..monitoring.alertmanager import Alert, AlertmanagerClient, BundleError
from ..monitoring.receivers import KIND_EMAIL, KIND_TEAMS, Receiver, ReceiverStore
from ..people import names
from ..shared import keep
from .areas import AREAS
from .delivery import DeliveryError, post_json, recipients, send_email
from .refs import resolver
from .routing import user_receiver_name
from .store import (
    MODE_WEEKLY,
    Subscription,
    SubscriptionStore,
    UserReceiver,
    UserReceiverStore,
    allowed,
)
from .weekly import Digest, Facts, collect_upcoming, portal_alerts, sections_for

logger = logging.getLogger(__name__)

RETRY_MINUTES = 30
KEEP_DAYS = 400
CHECK_SECONDS = 60
WEEKDAYS = ("Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag")

Secrets = Callable[[Receiver], tuple[str, str]]
Sender = Callable[[Receiver, Secrets, Digest, str, str], None]
"""(Ziel, Secrets, Übersicht, Woche, Besitzer) → versendet oder wirft DeliveryError."""


@dataclass(frozen=True)
class Target:
    key: str
    """Name wie im Alertmanager: ``ziel-<n>`` bzw. ``benutzer-<n>-ziel-<n>``."""
    title: str
    owner: str
    receiver: Receiver
    secrets: Secrets
    subscriptions: tuple[Subscription, ...]


@dataclass(frozen=True)
class DigestRun:
    week: str
    receiver: str
    title: str
    attempts: int
    ok: bool
    summary: str
    sent_at: datetime


def week_key(day: date) -> str:
    year, week, _ = day.isocalendar()
    return f"{year}-W{week:02d}"


def slot_for(now_local: datetime, weekday: int, hour: int, minute: int) -> datetime:
    """Zeitpunkt der Übersicht in der Woche von ``now_local`` (Montag bis Sonntag)."""
    monday = now_local.date() - timedelta(days=now_local.weekday())
    return datetime.combine(
        monday + timedelta(days=weekday), time(hour, minute), tzinfo=now_local.tzinfo
    )


class DigestLog:
    def __init__(self, database: Database) -> None:
        self._db = database

    @staticmethod
    def _row(row) -> DigestRun:  # type: ignore[no-untyped-def]
        return DigestRun(
            week=row["week"],
            receiver=row["receiver"],
            title=row["title"],
            attempts=row["attempts"],
            ok=bool(row["ok"]),
            summary=row["summary"],
            sent_at=from_db_timestamp(row["sent_at"]),
        )

    def get(self, week: str, receiver: str) -> DigestRun | None:
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM notification_digests WHERE week = ? AND receiver = ?",
                (week, receiver),
            ).fetchone()
        return self._row(row) if row else None

    def record(
        self, week: str, receiver: str, title: str, *, ok: bool, summary: str, now: datetime
    ) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT INTO notification_digests (week, receiver, title, attempts, ok, summary,"
                " sent_at) VALUES (?, ?, ?, 1, ?, ?, ?) ON CONFLICT (week, receiver) DO UPDATE"
                " SET title = excluded.title, attempts = attempts + 1, ok = excluded.ok,"
                " summary = excluded.summary, sent_at = excluded.sent_at",
                (week, receiver, title, int(ok), summary[:500], to_db_timestamp(now)),
            )

    def recent(self, limit: int = 30) -> list[DigestRun]:
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM notification_digests ORDER BY sent_at DESC, id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [self._row(row) for row in rows]

    def prune(self, now: datetime) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "DELETE FROM notification_digests WHERE sent_at < ?",
                (to_db_timestamp(now - timedelta(days=KEEP_DAYS)),),
            )


def send_digest(settings: Settings) -> Sender:
    """Versand je Art des Ziels; Mailserver aus den Einstellungen.

    Seit 3.64.0 stehen ``#``-Verweise in E-Mail und Teams als Name des Ziels mit Link, soweit der
    Besitzer des Ziels es sehen darf (``refs.py``). Ein Webhook bekommt die Texte unverändert und
    die aufgelösten Verweise zusätzlich unter ``links``."""
    resolve = resolver(settings)

    def send(receiver: Receiver, secrets: Secrets, digest: Digest, week: str, owner: str) -> None:
        raw = digest
        try:
            digest = resolve(receiver, raw)
        except Exception:  # Die Nachricht geht auch ohne aufgelöste Verweise raus.
            logger.warning("Verweise der Nachricht nicht aufgelöst", exc_info=True)
        if receiver.kind == KIND_EMAIL:
            send_email(
                settings.certificates.smtp,
                recipients(receiver.address),
                digest.title,
                digest.text(),
                digest.html(),
            )
            return
        try:
            url, token = secrets(receiver)
        except Exception as exc:  # SecretError: Schlüssel fehlt oder passt nicht
            raise DeliveryError(f"Adresse nicht lesbar ({type(exc).__name__})") from None
        if receiver.kind == KIND_TEAMS:
            post_json(url, digest.teams())
        else:
            post_json(url, replace(raw, refs=digest.refs).webhook(week, owner), token)

    return send


class WeeklyRunner:
    def __init__(
        self,
        database: Database,
        settings: Settings,
        *,
        receivers: ReceiverStore,
        user_receivers: UserReceiverStore,
        subscriptions: SubscriptionStore,
        alerts: Callable[[], list[Alert]] | None = None,
        send: Sender | None = None,
    ) -> None:
        self._db = database
        self.settings = settings
        self._receivers = receivers
        self._user_receivers = user_receivers
        self._subscriptions = subscriptions
        if alerts is None and settings.monitoring.enabled:
            url = settings.monitoring.alertmanager_url
            alerts = lambda: AlertmanagerClient(url).alerts()  # noqa: E731
        self._alerts = alerts
        self._send = send or send_digest(settings)
        self.log = DigestLog(database)
        self._lock = keep(database.path, "notifications.weekly", threading.Lock)

    # -- wann --------------------------------------------------------------------------------

    def _local(self, now: datetime) -> datetime:
        return now.astimezone(self.settings.display_timezone)

    def slot(self, now: datetime) -> datetime:
        hour, minute = self.settings.monitoring.weekly_hour_minute
        return slot_for(self._local(now), self.settings.monitoring.weekly_weekday, hour, minute)

    def next_slot(self, now: datetime) -> datetime:
        slot = self.slot(now)
        return slot if slot >= self._local(now) else slot + timedelta(days=7)

    def schedule_text(self) -> str:
        config = self.settings.monitoring
        return f"{WEEKDAYS[config.weekly_weekday]}, {config.weekly_time} Uhr"

    # -- wer ---------------------------------------------------------------------------------

    def targets(self) -> list[Target]:
        recipients = self._subscriptions.recipients()
        weekly = [
            s
            for s in self._subscriptions.everything()
            if s.mode == MODE_WEEKLY and allowed(s, recipients) and self._area_on(s)
        ]
        own: dict[int, UserReceiver] = {
            r.id: r for r in self._user_receivers.everything() if r.enabled
        }
        admin = {r.id: r for r in self._receivers.list() if r.enabled}
        grouped: dict[str, list[Subscription]] = {}
        heads: dict[str, tuple[str, str, Receiver, Secrets]] = {}
        for item in weekly:
            if item.user_receiver_id in own:
                receiver: Receiver = own[item.user_receiver_id]
                key = user_receiver_name(own[item.user_receiver_id])
                username = recipients[item.user_id].username if item.user_id else ""
                head = (
                    f"{receiver.name} ({names(self._db).text(username)})",
                    username,
                    receiver,
                    self._user_receivers.secrets,
                )
            elif item.monitor_receiver_id in admin:
                receiver = admin[item.monitor_receiver_id]
                key = f"ziel-{receiver.id}"
                head = (
                    f"{receiver.name} (Ziel der Verwaltung)",
                    receiver.name,
                    receiver,
                    self._receivers.secrets,
                )
            else:
                continue
            grouped.setdefault(key, []).append(item)
            heads[key] = head
        return [
            Target(key, *heads[key][:2], heads[key][2], heads[key][3], tuple(items))
            for key, items in sorted(grouped.items())
        ]

    def _area_on(self, subscription: Subscription) -> bool:
        area = AREAS.get(subscription.area)
        return area is not None and self.settings.is_enabled(area.app)

    # -- was ---------------------------------------------------------------------------------

    def facts(self, now: datetime) -> Facts:
        facts = Facts()
        if self._alerts is not None:
            try:
                facts.alerts = portal_alerts(self._alerts())
            except BundleError as exc:
                facts.alert_problem = str(exc)
        local = self._local(now)
        facts.upcoming = collect_upcoming(
            self._db,
            today=local.date(),
            now=now,
            base_url=self.settings.base_url or "",
            enabled=self.settings.is_enabled,
            certificate_skip_statuses=self.settings.certificates.notify_skip_statuses,
        )
        return facts

    def digest(
        self, subscriptions: tuple[Subscription, ...], facts: Facts, now: datetime
    ) -> Digest:
        local = self._local(now)
        sections = [
            section
            for item in sorted(subscriptions, key=lambda s: (s.area, s.id))
            for section in sections_for(item, facts)
        ]
        year, week, _ = local.date().isocalendar()
        return Digest(
            title=f"Wochenübersicht {self.settings.title}: KW {week}/{year}",
            intro=f"Stand {local:%d.%m.%Y %H:%M}. Offene Alarme und was in den nächsten Wochen"
            " kommt, je Abonnement „wöchentlich“.",
            sections=tuple(sections),
            base_url=self.settings.base_url or "",
        )

    # -- Versand -----------------------------------------------------------------------------

    def _deliver(self, target: Target, facts: Facts, now: datetime, week: str) -> tuple[bool, str]:
        digest = self.digest(target.subscriptions, facts, now)
        if digest.empty:
            return True, "ohne Inhalt, nichts gesendet"
        try:
            self._send(target.receiver, target.secrets, digest, week, target.owner)
        except DeliveryError as exc:
            return False, str(exc)
        lines = sum(len(s.lines) + s.more for s in digest.sections)
        return True, f"gesendet, {len(digest.sections)} Abschnitte, {lines} Einträge"

    def run_due(self, now: datetime | None = None) -> str | None:
        """Versendet, was jetzt fällig ist; None, wenn heute nicht der Tag ist."""
        now = now or utc_now()
        local = self._local(now)
        slot = self.slot(now)
        if local < slot or local.date() != slot.date():
            return None
        week = week_key(slot.date())
        with self._lock:
            pending: list[Target] = []
            for target in self.targets():
                previous = self.log.get(week, target.key)
                if previous is not None and (
                    previous.ok or now - previous.sent_at < timedelta(minutes=RETRY_MINUTES)
                ):
                    continue
                pending.append(target)
            if not pending:
                return None
            return self._run(pending, now, week)

    def send_now(self, now: datetime | None = None) -> str:
        """„Jetzt senden“ der Verwaltung: an alle Ziele, unabhängig vom Takt."""
        now = now or utc_now()
        with self._lock:
            return self._run(self.targets(), now, f"manuell:{to_db_timestamp(now)}")

    def _run(self, targets: list[Target], now: datetime, week: str) -> str:
        facts = self.facts(now)
        sent = empty = failed = 0
        for target in targets:
            ok, summary = self._deliver(target, facts, now, week)
            self.log.record(week, target.key, target.title, ok=ok, summary=summary, now=now)
            if not ok:
                failed += 1
                logger.warning("Wochenübersicht an %s: %s", target.key, summary)
            elif summary.startswith("ohne Inhalt"):
                empty += 1
            else:
                sent += 1
        self.log.prune(now)
        text = f"{sent} gesendet, {empty} ohne Inhalt, {failed} gescheitert"
        record_job(self._db, JOB_WEEKLY, ok=not failed, summary=f"{week}: {text}")
        return text

    def preview(self, subscriptions: list[Subscription], now: datetime | None = None) -> Digest:
        now = now or utc_now()
        recipients = self._subscriptions.recipients()
        weekly = tuple(
            s
            for s in subscriptions
            if s.mode == MODE_WEEKLY and allowed(s, recipients) and self._area_on(s)
        )
        return self.digest(weekly, self.facts(now), now)


async def run_weekly_scheduler(runner: WeeklyRunner) -> None:
    """Prüft jede Minute, ob die Wochenübersicht fällig ist."""
    while True:
        try:
            await asyncio.to_thread(runner.run_due)
        except Exception:  # ein Fehler darf den Takt nicht beenden
            logger.exception("Wochenübersicht fehlgeschlagen")
        await asyncio.sleep(CHECK_SECONDS)
