"""Erinnerung an den Ablauf des eigenen Zugriffstokens für Azure DevOps (seit 4.3.0).

Wer unter „Konto“ ein Ablaufdatum einträgt, bekommt 14 und 3 Tage vorher und am Ablauftag je eine
Nachricht an das persönliche Standardziel (Mein Konto → Benachrichtigungen). War das Portal an
einem dieser Tage aus oder scheiterte der Versand, holt der nächste Lauf ihn nach; übersprungene
Stufen kommen nicht einzeln hinterher. Ohne Ziel bleibt der Hinweis im Portal
(``DevopsAccounts.notice``); die Stufe gilt dann als offen, bis es ein Ziel gibt.

Azure DevOps kennt für ein fremdes Token keine Abfrage des Ablaufs, die mit dem Recht
„Arbeitselemente“ geht. Deshalb trägt die Person das Datum ein.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from zoneinfo import ZoneInfo

from .db import Database, utc_now
from .devopsaccounts import expiry_text, stage_for
from .jobs import JOB_DEVOPS_REMINDER, record_job, run_periodic

logger = logging.getLogger(__name__)

FROM_HOUR = 8
"""Ortszeit; vorher geht nichts raus."""
CHECK_SECONDS = 3600


class ReminderError(Exception):
    """Versand gescheitert; die Meldung ist ohne Secrets."""


@dataclass(frozen=True)
class Reminder:
    user_id: int
    username: str
    expires_on: date
    title: str
    text: str
    key: str
    """Tag (JJJJ-MM-TT), an Webhooks als ``day``."""


Send = Callable[[Reminder], bool]
"""True gesendet, False kein Ziel; wirft ``ReminderError``."""


class DevopsReminder:
    def __init__(self, database: Database, zone: ZoneInfo, send: Send) -> None:
        self._db = database
        self._zone = zone
        self._send = send

    def run_due(self, now: datetime | None = None) -> tuple[int, int]:
        """(gesendet, gescheitert); vor ``FROM_HOUR`` geschieht nichts."""
        local = (now or utc_now()).astimezone(self._zone)
        if local.hour < FROM_HOUR:
            return 0, 0
        today = local.date()
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT t.user_id, t.expires_on, t.reminded, u.username FROM user_devops_tokens t"
                " JOIN users u ON u.id = t.user_id"
                " WHERE t.expires_on IS NOT NULL AND u.disabled_at IS NULL ORDER BY t.user_id"
            ).fetchall()
        sent = failed = 0
        for row in rows:
            expires_on = date.fromisoformat(row["expires_on"])
            stage = stage_for((expires_on - today).days)
            if stage is None or (row["reminded"] is not None and row["reminded"] <= stage):
                continue
            state = expiry_text(expires_on, today)
            reminder = Reminder(
                user_id=row["user_id"],
                username=row["username"],
                expires_on=expires_on,
                title=f"Zugriffstoken für Azure DevOps {state}",
                text=f"Dein im Portal hinterlegtes Zugriffstoken {state}. Ein abgelaufenes"
                " Token lehnt Azure DevOps ab, dann entstehen keine Tickets mehr aus dem Portal."
                " Bitte dort ein neues Token erstellen und"
                " unter „Konto“ eintragen.",
                key=today.isoformat(),
            )
            try:
                delivered = self._send(reminder)
            except Exception as exc:  # eine Person darf die übrigen nicht aufhalten
                failed += 1
                reason = str(exc) if isinstance(exc, ReminderError) else type(exc).__name__
                logger.warning("Erinnerung an %s nicht zugestellt: %s", row["username"], reason)
                continue
            if delivered:
                sent += 1
                self._mark(row["user_id"], row["expires_on"], stage)
        if sent or failed:
            summary = f"{sent} gesendet, {failed} gescheitert"
            record_job(self._db, JOB_DEVOPS_REMINDER, ok=not failed, summary=summary)
        return sent, failed

    def _mark(self, user_id: int, expires_on: str, stage: int) -> None:
        # Nur zum selben Datum: Während des Versands kann die Person ein neues eintragen.
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE user_devops_tokens SET reminded = ? WHERE user_id = ? AND expires_on = ?",
                (stage, user_id, expires_on),
            )


async def run_reminder_scheduler(reminder: DevopsReminder) -> None:
    """Prüft stündlich; ein Fehler beendet den Takt nicht."""
    await run_periodic(JOB_DEVOPS_REMINDER, reminder.run_due, interval=CHECK_SECONDS, log=logger)
