"""Monitoring: eine Nachricht nach dem Ende einer Wartung mit den noch offenen Alarmen.

Der Alertmanager meldet nach einer Wartung nicht alles von selbst. Er merkt sich je Empfänger,
welche Alarme er zuletzt gemeldet hat; ein Alarm, den er schon vor der Wartung gemeldet hat, kommt
erst mit der nächsten Wiederholung wieder (Warnung: Stunden später). Diese Lücke schließt das
Portal: Endet eine Wartung (einmalig oder Termin eines Wartungsfensters, planmäßig oder von Hand
aufgehoben), bekommt jedes Ziel **eine** Nachricht mit den Alarmen der betroffenen Server, die
noch offen sind.

**Keine doppelten Nachrichten.** Den Rest meldet der Alertmanager innerhalb seines Takts
(``MONITORING_GROUP_INTERVAL_MINUTES``) selbst. Sein Gedächtnis lässt sich nicht lesen oder
setzen, aber zwei Fälle stehen fest (:func:`_announced_anyway`):

* Der Alarm begann erst in der Wartung: Er war nie gemeldet.
* Die Wartung dauerte mindestens so lange wie der Abstand der Wiederholung (kritisch 60 Minuten,
  Warnung 24 Stunden): Die Wiederholung ist beim Ende fällig.

Diese Alarme nennt die Nachricht nur als Zahl; bleibt sonst nichts, geht keine raus. Dasselbe gilt
für einen Alarm in derselben Gruppe (Server, Alarmart, Stufe) wie ein neuer: Der Alertmanager
meldet die ganze Gruppe. Im Zweifel lieber doppelt als gar nicht.

Nicht dabei sind Alarme, die noch eine andere Stummschaltung, eine Quittierung oder die
Unterdrückung (Server darüber ausgefallen) verdeckt.

**Genau einmal.** Grundlage sind die Stummschaltungen im Alertmanager; er behält abgelaufene fünf
Tage. Ein Merker in der Datenbank hält fest, bis wohin ihre Enden bearbeitet sind und welche
Ziele die Nachricht schon haben. Ist der Alertmanager oder ein Ziel nicht erreichbar, bleibt der
Merker stehen und der nächste Lauf holt es nach, höchstens :data:`MAX_LATE` nach dem Ende.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from .. import teamscope
from ..config import Settings
from ..db import Database, from_db_timestamp, to_db_timestamp, utc_now
from ..jobs import JOB_MAINTENANCE_END, run_periodic
from ..notifications.delivery import DeliveryError
from ..notifications.digest import Secrets, Sender, send_digest
from ..notifications.weekly import Digest, Line, Section
from ..runtime_settings import SettingsStore
from ..shared import keep
from .alertmanager import Alert, AlertmanagerClient, BundleError
from .alertmemory import AlertMemory
from .config import MonitoringSettings
from .hints import AREA, MAX_LINES, alert_line
from .maintenance_scope import SERVER_LABEL, TEAM_LABEL, Scope
from .receivers import SEVERITY_CRITICAL, Receiver

logger = logging.getLogger(__name__)

STATE_KEY = "monitoring.maintenance_end"
TICK_SECONDS = 60
MAX_LATE = timedelta(hours=1)
"""So lange nach dem Ende einer Wartung geht die Nachricht noch raus."""
RETRY = timedelta(minutes=5)
"""Abstand der Versuche an ein Ziel, das die Nachricht nicht annahm."""
MAX_TITLES = 5

Targets = Callable[[Iterable[Alert]], list[tuple[str, Receiver, Secrets]]]


@dataclass(frozen=True)
class Maintenance:
    """Eine begonnene Wartung, wie sie im Alertmanager steht."""

    id: str
    scope: Scope
    starts_at: datetime
    ends_at: datetime

    def covers(self, alert: Alert) -> bool:
        server = alert.labels.get(SERVER_LABEL, "")
        return bool(server) and self.scope.covers(server, alert.labels.get(TEAM_LABEL, ""))


@dataclass
class Progress:
    since: datetime
    """Enden bis hierhin sind bearbeitet."""
    sent: dict[str, list[str]] = field(default_factory=dict)
    """Wartungen danach: welche Ziele die Nachricht schon haben."""


def _maintenances(client: AlertmanagerClient, now: datetime) -> list[Maintenance]:
    """Begonnene Wartungen; eine vor ihrem Beginn aufgehobene hat keine Dauer und fehlt."""
    return [
        Maintenance(s.id, s.scope, s.starts_at, s.ends_at)
        for s in client.silences()
        if s.scope is not None
        and s.starts_at is not None
        and s.ends_at is not None
        and s.starts_at <= now
        and s.ends_at > s.starts_at
    ]


def _open(alert: Alert) -> bool:
    return alert.state != "suppressed" and not alert.silenced_by and not alert.inhibited_by


def muted_since(
    alert: Alert, ended: Iterable[Maintenance], every: Sequence[Maintenance]
) -> datetime:
    """Seit wann der Alarm bis zum Ende durchgehend in Wartung war; überlappende oder
    aneinander anschließende Wartungen zählen zusammen."""
    begin = min(m.starts_at for m in ended if m.covers(alert))
    for item in sorted(
        (m for m in every if m.covers(alert)), key=lambda m: m.ends_at, reverse=True
    ):
        if item.starts_at < begin <= item.ends_at:
            begin = item.starts_at
    return begin


def _announced_anyway(
    alert: Alert, begin: datetime, end: datetime, config: MonitoringSettings
) -> tuple[bool, bool]:
    """(neu in der Wartung, Wiederholung beim Ende fällig): Beides meldet der Alertmanager."""
    since = min((t for t in (alert.began_at, alert.starts_at) if t is not None), default=None)
    repeat = (
        timedelta(minutes=config.repeat_critical_minutes)
        if alert.severity == SEVERITY_CRITICAL
        else timedelta(hours=config.repeat_warning_hours)
    )
    return since is not None and since >= begin, end - begin >= repeat


def still_open(
    alerts: Sequence[Alert],
    ended: Sequence[Maintenance],
    every: Sequence[Maintenance],
    config: MonitoringSettings,
) -> tuple[list[Alert], int]:
    """(Alarme für die Nachricht, Zahl der übrigen, die der Alertmanager selbst meldet)."""
    mine: list[Alert] = []
    fresh_groups: set[tuple[str, str, str]] = set()
    rest = 0

    def group(alert: Alert) -> tuple[str, str, str]:
        return alert.labels.get(SERVER_LABEL, ""), alert.name, alert.severity

    for alert in alerts:
        over = [m for m in ended if m.covers(alert)]
        if not over or not _open(alert):
            continue
        begin = muted_since(alert, over, every)
        fresh, due = _announced_anyway(alert, begin, max(m.ends_at for m in over), config)
        if fresh:
            fresh_groups.add(group(alert))
        if fresh or due:
            rest += 1
        else:
            mine.append(alert)
    kept = [a for a in mine if group(a) not in fresh_groups]
    kept.sort(key=lambda a: (a.severity != SEVERITY_CRITICAL, a.labels.get(SERVER_LABEL, "")))
    return kept, rest + len(mine) - len(kept)


def message(
    alerts: Sequence[Alert], rest: int, ended: Sequence[Maintenance], settings: Settings
) -> Digest:
    count = len(alerts)
    titles = list(dict.fromkeys(m.scope.title for m in ended))
    names = ", ".join(titles[:MAX_TITLES])
    if len(titles) > MAX_TITLES:
        names += f" und {len(titles) - MAX_TITLES} weitere"
    end = max(m.ends_at for m in ended).astimezone(settings.display_timezone)
    if count == 1:
        title = f"Nach der Wartung noch offen: {alerts[0].summary}"
        what = "Dieser Alarm war schon vorher gemeldet und besteht weiter."
    else:
        title = f"Nach der Wartung noch offen: {count} Alarme"
        what = "Diese Alarme waren schon vorher gemeldet und bestehen weiter."
    intro = f"Wartung beendet am {end:%d.%m.%Y %H:%M}: {names}. {what}"
    if rest == 1:
        intro += " Ein weiterer offener Alarm kommt als eigene Nachricht."
    elif rest:
        intro += f" {rest} weitere offene Alarme kommen als eigene Nachrichten."
    base = (settings.base_url or "").rstrip("/")
    return Digest(
        title=title,
        intro=intro,
        sections=(
            Section(
                AREA,
                "Alarm" if count == 1 else "Alarme",
                tuple(alert_line(alert) for alert in alerts[:MAX_LINES]),
                max(count - MAX_LINES, 0),
            ),
        ),
        base_url=base,
        links=(Line("Alarme im Portal", f"{base}/{AREA}/"),) if base else (),
        footer="Benachrichtigungen ändern",
        kind="portal.alert.maintenance_end",
        period="day",
    )


class MaintenanceEnd:
    def __init__(
        self,
        database: Database,
        settings: Settings,
        client: AlertmanagerClient,
        targets: Targets,
        *,
        deliver: Sender | None = None,
    ) -> None:
        """``targets`` nennt die Ziele, an die der Alertmanager Alarme leitet (``hints``)."""
        self._settings = settings
        self._client = client
        self._targets = targets
        self._deliver = deliver or send_digest(settings)
        self._store = SettingsStore(database)
        self._memory = AlertMemory(database)
        self._lock = keep(database.path, "monitoring.maintenance_end", threading.Lock)
        self._retry_at: dict[str, datetime] = {}

    def _load(self) -> Progress | None:
        raw = self._store.meta(STATE_KEY)
        if not raw:
            return None
        try:
            data = json.loads(raw)
            sent = {str(k): [str(n) for n in v] for k, v in data["sent"].items()}
            return Progress(from_db_timestamp(data["since"]), sent)
        except (ValueError, KeyError, TypeError, AttributeError):
            return None

    def _save(self, progress: Progress) -> None:
        data = {"since": to_db_timestamp(progress.since), "sent": progress.sent}
        self._store.set_meta(STATE_KEY, json.dumps(data))

    @teamscope.unrestricted()
    def run(self, now: datetime | None = None) -> int:
        """Ein Lauf; Zahl der verschickten Nachrichten. ``BundleError``, wenn der Alertmanager
        nicht antwortet: Dann bleibt der Merker stehen."""
        with self._lock:
            # Volle Sekunden wie im Merker; ein Ende in der laufenden folgt im nächsten Lauf.
            return self._run((now or utc_now()).replace(microsecond=0))

    def _run(self, now: datetime) -> int:
        progress = self._load()
        if progress is None:  # Erster Lauf: Was vorher endete, ist nicht mehr zu melden.
            self._save(Progress(now))
            return 0
        every = _maintenances(self._client, now)
        after = max(progress.since, now - MAX_LATE)
        ended = [m for m in every if after < m.ends_at <= now]
        if not ended:
            return 0
        alerts = [
            a
            for a in self._memory.observe(self._client.alerts(), now)
            if _open(a) and any(m.covers(a) for m in ended)
        ]
        sent, complete = 0, True
        for name, receiver, secrets in self._targets(alerts):
            todo = [m for m in ended if name not in progress.sent.get(m.id, ())]
            found, rest = still_open(
                [a for a in alerts if name in a.receivers], todo, every, self._settings.monitoring
            )
            if not found:
                continue
            concerned = [m for m in todo if any(m.covers(a) for a in found)]
            digest = message(found, rest, concerned, self._settings)
            if not self._send(name, receiver, secrets, digest, now):
                complete = False
                continue
            sent += 1
            for item in todo:
                progress.sent.setdefault(item.id, []).append(name)
            self._save(progress)  # gleich, damit ein Neustart hier nichts wiederholt
        if complete:
            self._save(Progress(now))
        return sent

    def _send(
        self, name: str, receiver: Receiver, secrets: Secrets, digest: Digest, now: datetime
    ) -> bool:
        if now < self._retry_at.get(name, now):
            return False
        try:
            self._deliver(
                receiver,
                secrets,
                digest,
                f"{now.astimezone(self._settings.display_timezone):%Y-%m-%d}",
                "",
            )
        except DeliveryError as exc:  # Meldung ohne Secrets (delivery.py)
            logger.warning("Meldung nach der Wartung an Ziel %s: %s", receiver.name, exc)
        except Exception as exc:  # Ein Ziel darf die anderen nicht aufhalten.
            logger.error(
                "Meldung nach der Wartung an Ziel %s: %s", receiver.name, type(exc).__name__
            )
        else:
            self._retry_at.pop(name, None)
            return True
        self._retry_at[name] = now + RETRY
        return False


async def run_maintenance_end(runner: MaintenanceEnd, database: Database) -> None:
    """Je Minute nach beendeten Wartungen sehen; der Lauf steht auf der Seite Info."""
    await run_periodic(
        JOB_MAINTENANCE_END,
        runner.run,
        interval=TICK_SECONDS,
        log=logger,
        database=database,
        summary=lambda sent: f"{sent} Nachrichten verschickt",
        expected=(BundleError,),
        expected_level=logging.DEBUG,
    )
