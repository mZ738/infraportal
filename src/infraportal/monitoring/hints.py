"""Monitoring: Hinweise zu einem Alarm an seine Ziele und „Ich kümmere mich“ (seit 3.63.0).

Ein Hinweis (``alertnotes.AlertNote``) sagt den Zielen eines Alarms, dass jemand ihn geklärt,
quittiert, angenommen oder abgegeben hat. Wer das ist: genau die Empfänger, an die der
Alertmanager den Alarm leitet. Er nennt sie je Alarm (Feld ``receivers`` der API, gemessen mit
0.35.1); das Portal bildet die Routen also nicht nach. Verschickt wird in der Form der
Wochenübersicht (``notifications.weekly.Digest``) über deren Versand: Der Alertmanager kennt
solche Ereignisse nicht.

Grenzen: Ohne aktiven Alarm gibt es keinen Hinweis (nichts geht an Ziele, die den Alarm nie
bekamen). Der Versand läuft neben der Anfrage; scheitert er, steht das im Protokoll des
Dienstes, nicht auf der Seite.

Eine Aktion über mehrere Alarme (seit 5.0.0, ``web/alerts_bulk.py``) ergibt je Ziel eine
Nachricht (:meth:`HintService.announce`). Sie nennt und zählt nur die Alarme, die der
Alertmanager auch einzeln an dieses Ziel leitet.
"""

from __future__ import annotations

import logging
import re
import threading
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime

from ..alertnotes import ACKED, CLAIMED, CLEARED, RELEASED, AlertNote
from ..config import Settings
from ..db import Database, from_db_timestamp, to_db_timestamp, utc_now
from ..notifications.delivery import DeliveryError
from ..notifications.digest import Secrets, Sender, send_digest
from ..notifications.store import UserReceiverStore
from ..notifications.weekly import Digest, Line, Section
from .alertmanager import Alert, AlertmanagerClient, BundleError
from .receivers import Receiver, ReceiverStore

logger = logging.getLogger(__name__)

AREA = "monitoring"
MAX_LINES = 20
"""So viele Alarme nennt ein Sammelhinweis; der Rest steht als Zahl darunter."""
_ADMIN = re.compile(r"ziel-(\d+)")
_USER = re.compile(r"benutzer-(\d+)-ziel-(\d+)")


@dataclass(frozen=True)
class Claim:
    username: str
    at: datetime


class ClaimStore:
    """Wer sich eines Alarms angenommen hat (Tabelle ``alert_claim``)."""

    def __init__(self, database: Database) -> None:
        self._db = database

    def get(self, fingerprint: str) -> Claim | None:
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT username, claimed_at FROM alert_claim WHERE fingerprint = ?",
                (fingerprint,),
            ).fetchone()
        return Claim(row["username"], from_db_timestamp(row["claimed_at"])) if row else None

    def claim(self, fingerprint: str, username: str, now: datetime) -> None:
        with self._db.connect() as conn:
            conn.execute(
                "INSERT INTO alert_claim (fingerprint, username, claimed_at) VALUES (?, ?, ?)"
                " ON CONFLICT(fingerprint) DO UPDATE SET username = excluded.username,"
                " claimed_at = excluded.claimed_at",
                (fingerprint, username, to_db_timestamp(now)),
            )

    def release(self, fingerprint: str) -> bool:
        with self._db.connect() as conn:
            done = conn.execute("DELETE FROM alert_claim WHERE fingerprint = ?", (fingerprint,))
            return done.rowcount > 0


def _same(left: str, right: str) -> bool:
    return left.casefold() == right.casefold()


def matching(alerts: list[Alert], note: AlertNote) -> list[Alert]:
    """Die Alarme, die der Hinweis meint: der eine mit dem Fingerabdruck oder alle der Regel
    mit diesen Labels (Warnung und kritisch derselben Sache)."""
    if note.fingerprint:
        return [a for a in alerts if a.fingerprint == note.fingerprint]
    if not note.alertname:
        return []
    return [
        a
        for a in alerts
        if a.name == note.alertname
        and all(_same(a.labels.get(key, ""), value) for key, value in note.match.items())
    ]


def _reason(note: AlertNote) -> str:
    if not note.reason:
        return "Ohne Angabe eines Grundes."
    # Der Grund ist freier Text; der Satz danach braucht ein Ende davor.
    return f"Grund: {note.reason}" + ("" if note.reason.endswith((".", "!", "?")) else ".")


def message(note: AlertNote, alert: Alert, now: datetime, settings: Settings) -> Digest:
    """Titel und Text des Hinweises; Zeiten in der Zeitzone der Anzeige."""
    zone = settings.display_timezone

    def local(moment: datetime) -> str:
        return f"{moment.astimezone(zone):%d.%m.%Y %H:%M}"

    summary = alert.summary
    if note.kind == CLEARED:
        title = f"Geklärt: {summary}"
        intro = (
            f"{note.by} hat den Befund am {local(now)} als geklärt markiert. {_reason(note)}"
            " Der Alarm endet mit der nächsten Auswertung; ein neues Ereignis meldet sich"
            " wieder."
        )
    elif note.kind == ACKED:
        length = "unbegrenzt" if note.forever or note.until is None else f"bis {local(note.until)}"
        title = f"Quittiert ({length}): {summary}"
        intro = (
            f"{note.by} hat den Alarm am {local(now)} quittiert, {length}. {_reason(note)}"
            " Der Alarm bleibt aktiv, wird so lange aber nicht mehr gemeldet."
        )
    elif note.kind == CLAIMED:
        title = f"In Arbeit: {summary}"
        intro = f"{note.by} kümmert sich seit {local(now)} um diesen Alarm."
        if note.previous:
            intro += f" Übernommen von {note.previous}."
    else:
        title = f"Wieder frei: {summary}"
        intro = (
            f"{note.by} hat den Alarm am {local(now)} abgegeben. Es kümmert sich gerade"
            " niemand darum."
        )
    base = (settings.base_url or "").rstrip("/")
    return Digest(
        title=title,
        intro=intro,
        sections=(
            Section(
                AREA,
                "Alarm",
                (Line(summary, alert.annotations.get("url", ""), alert.severity),),
            ),
        ),
        base_url=base,
        links=(Line("Alarme im Portal", f"{base}/{AREA}/"),) if base else (),
        footer="Benachrichtigungen ändern",
        kind=f"portal.alert.{note.kind}",
        period="day",
    )


def alert_line(alert: Alert, extra: str = "") -> Line:
    """Ein Alarm als Zeile einer Sammelnachricht: Text, Server (falls nicht genannt), Link."""
    text = alert.summary
    server = alert.labels.get("server", "")
    if server and server.casefold() not in text.casefold():
        text += f" ({server})"
    return Line(text + extra, alert.annotations.get("url", ""), alert.severity)


def collective(
    items: Sequence[tuple[AlertNote, Alert]], now: datetime, settings: Settings
) -> Digest:
    """Ein Hinweis für mehrere Alarme derselben Aktion (Person, Grund und Dauer sind gleich).

    Aufbau und ``type`` wie bei einem einzelnen; statt eines Alarms stehen alle im Abschnitt."""
    zone = settings.display_timezone
    note, count = items[0][0], len(items)

    def local(moment: datetime) -> str:
        return f"{moment.astimezone(zone):%d.%m.%Y %H:%M}"

    if note.kind == CLEARED:
        title = f"Geklärt: {count} Alarme"
        intro = (
            f"{note.by} hat {count} Befunde am {local(now)} als geklärt markiert."
            f" {_reason(note)} Die Alarme enden mit der nächsten Auswertung; ein neues Ereignis"
            " meldet sich wieder."
        )
    elif note.kind == ACKED:
        length = "unbegrenzt" if note.forever or note.until is None else f"bis {local(note.until)}"
        title = f"Quittiert ({length}): {count} Alarme"
        intro = (
            f"{note.by} hat {count} Alarme am {local(now)} quittiert, {length}. {_reason(note)}"
            " Die Alarme bleiben aktiv, werden so lange aber nicht mehr gemeldet."
        )
    elif note.kind == CLAIMED:
        title = f"In Arbeit: {count} Alarme"
        intro = f"{note.by} kümmert sich seit {local(now)} um {count} Alarme."
    else:
        title = f"Wieder frei: {count} Alarme"
        intro = (
            f"{note.by} hat {count} Alarme am {local(now)} abgegeben. Es kümmert sich gerade"
            " niemand darum."
        )

    lines = tuple(
        alert_line(alert, f", übernommen von {item.previous}" if item.previous else "")
        for item, alert in items[:MAX_LINES]
    )
    base = (settings.base_url or "").rstrip("/")
    return Digest(
        title=title,
        intro=intro,
        sections=(Section(AREA, "Alarme", lines, count - len(lines)),),
        base_url=base,
        links=(Line("Alarme im Portal", f"{base}/{AREA}/"),) if base else (),
        footer="Benachrichtigungen ändern",
        kind=f"portal.alert.{note.kind}",
        period="day",
    )


def _in_thread(work: Callable[[], object]) -> None:
    threading.Thread(target=work, name="alarm-hinweis", daemon=True).start()


class HintService:
    def __init__(
        self,
        settings: Settings,
        client: AlertmanagerClient,
        receivers: ReceiverStore,
        user_receivers: UserReceiverStore,
        *,
        deliver: Sender | None = None,
        spawn: Callable[[Callable[[], object]], None] | None = None,
        name: Callable[[str], str] = str,
    ) -> None:
        """``name`` macht aus einem Benutzernamen den Anzeigenamen (people.py)."""
        self._name = name
        self._settings = settings
        self._client = client
        self._receivers = receivers
        self._user_receivers = user_receivers
        self._deliver = deliver or send_digest(settings)
        self._spawn = spawn

    def targets(self, alerts: Iterable[Alert]) -> list[tuple[str, Receiver, Secrets]]:
        """Die eingeschalteten Ziele, an die der Alertmanager diese Alarme leitet, mit ihrem
        Namen dort."""
        names = {name for alert in alerts for name in alert.receivers}
        own = {r.id: r for r in self._user_receivers.everything() if r.enabled}
        found: list[tuple[str, Receiver, Secrets]] = []
        for name in sorted(names):
            if match := _USER.fullmatch(name):
                user_receiver = own.get(int(match.group(2)))
                if user_receiver is not None and user_receiver.user_id == int(match.group(1)):
                    found.append((name, user_receiver, self._user_receivers.secrets))
            elif match := _ADMIN.fullmatch(name):
                receiver = self._receivers.get(int(match.group(1)))
                if receiver is not None and receiver.enabled:
                    found.append((name, receiver, self._receivers.secrets))
        return found

    def sink(self, note: AlertNote) -> None:
        """Abnehmer für ``AlertNotes``: verschickt neben der Anfrage."""
        self._beside(note, lambda: self.send(note))

    def announce(self, notes: Sequence[AlertNote], alerts: list[Alert]) -> None:
        """Hinweise einer Aktion über mehrere Alarme, je Ziel gesammelt (seit 5.0.0).

        ``alerts`` ist die Liste, mit der die Aktion gearbeitet hat; der Alertmanager wird nicht
        noch einmal gefragt."""
        if notes:
            self._beside(notes[0], lambda: self.send_all(notes, alerts))

    def _beside(self, note: AlertNote, work: Callable[[], object]) -> None:
        """Verschickt neben der Anfrage; ein Fehler steht im Protokoll des Dienstes."""

        def quietly() -> None:
            try:
                work()
            except Exception as exc:  # Läuft neben der Anfrage: Niemand sonst finge das ab.
                logger.error("Hinweis %s: %s", note.kind, type(exc).__name__)

        if self._settings.monitoring.enabled:
            (self._spawn or _in_thread)(quietly)

    def send(self, note: AlertNote) -> int:
        """Verschickt den Hinweis; liefert, an wie viele Ziele er ging."""
        try:
            alerts = matching(self._client.alerts(), note)
        except BundleError:
            logger.warning("Hinweis %s: Alertmanager nicht erreichbar, nichts gesendet", note.kind)
            return 0
        return self._send_single(note, alerts, utc_now())

    def send_all(self, notes: Sequence[AlertNote], alerts: list[Alert]) -> int:
        """Je Ziel eine Nachricht; bekommt ein Ziel nur einen der Alarme, die für einzelne."""
        now = utc_now()
        pairs = [(note, found) for note in notes if (found := matching(alerts, note))]
        if not pairs:
            return 0
        if len(pairs) == 1:
            return self._send_single(*pairs[0], now)
        sent = 0
        for name, receiver, secrets in self.targets(a for _, found in pairs for a in found):
            mine = [
                (self._shown(note), reached[0])
                for note, found in pairs
                if (reached := [a for a in found if name in a.receivers])
            ]
            digest = (
                message(*mine[0], now, self._settings)
                if len(mine) == 1
                else collective(mine, now, self._settings)
            )
            sent += self._deliver_to(receiver, secrets, digest, notes[0], now)
        logger.info("Sammelhinweis %s zu %d Alarmen: an %d Ziele", notes[0].kind, len(pairs), sent)
        return sent

    def _shown(self, note: AlertNote) -> AlertNote:
        return replace(note, by=self._name(note.by), previous=self._name(note.previous))

    def _send_single(self, note: AlertNote, alerts: list[Alert], now: datetime) -> int:
        if not alerts:
            return 0
        digest = message(self._shown(note), alerts[0], now, self._settings)
        sent = sum(
            self._deliver_to(receiver, secrets, digest, note, now)
            for _, receiver, secrets in self.targets(alerts)
        )
        logger.info("Hinweis %s zu %s: an %d Ziele", note.kind, alerts[0].name, sent)
        return sent

    def _deliver_to(
        self, receiver: Receiver, secrets: Secrets, digest: Digest, note: AlertNote, now: datetime
    ) -> bool:
        try:
            self._deliver(receiver, secrets, digest, f"{now:%Y-%m-%d}", note.by)
        except DeliveryError as exc:  # Meldung ohne Secrets (delivery.py)
            logger.warning("Hinweis %s an Ziel %s: %s", note.kind, receiver.name, exc)
        except Exception as exc:  # Ein Ziel darf die anderen nicht aufhalten.
            logger.error("Hinweis %s an Ziel %s: %s", note.kind, receiver.name, type(exc).__name__)
        else:
            return True
        return False


__all__ = ["ACKED", "CLAIMED", "CLEARED", "RELEASED", "Claim", "ClaimStore", "HintService"]
