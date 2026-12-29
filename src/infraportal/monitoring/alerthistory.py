"""Monitoring: Verlauf der Alarme für die Seite „Alarmstatistik“.

Der Alertmanager kennt nur, was gerade aktiv ist, und ``alertmemory.py`` vergisst einen beendeten
Alarm. Hier steht je Alarm eine schlanke Zeile: Art, Stufe, Ziel, Team, Beginn und Ende. Wer einen
Alarm quittiert oder angenommen hat, steht nicht dabei: Ausgewertet wird, was meldet, nicht, wer
arbeitet.

**Was zählt:** ein Alarm, der wenigstens einmal wirklich gemeldet war. Lief er von Anfang bis Ende
in einer Wartung (Stummschaltung eines Servers, aller Server oder eines Teams), war er erwartet;
hing er die ganze Zeit unter einer Ursache (unterdrückt), hat er selbst nichts gemeldet. Beides
verfälschte die Rangliste und fällt deshalb weg. Eine Quittierung ändert nichts: Der Alarm war da.

**Wiederholungen** zählen einzeln. Eine Lücke bis :data:`GAP` gilt als derselbe Alarm, ebenso ein
Alarm, den der Alertmanager seit vor der Lücke kennt: So zerfällt er nicht, wenn das Bündel oder
das Portal neu startet.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from statistics import median

from ..db import Database, from_db_timestamp, to_db_timestamp
from ..runtime_settings import SettingsStore
from .alertmanager import Alert, Silence
from .maintenance_scope import SERVER_LABEL, TEAM_LABEL
from .rules import PARENT_DOWN, TEST_ALERT, WATCHDOG

GAP = timedelta(minutes=5)
PERIODS = (7, 30, 90)
KEEP_DAYS = 95
"""Etwas länger als der längste Zeitraum; danach räumt der Lauf auf."""
SINCE_KEY = "monitoring.alert_history_since"
TARGET_LABELS = (SERVER_LABEL, "certificate", "endpoint", "sid", "group", "name", "collector")
"""Labels, aus denen das Ziel kommt; das erste vorhandene gilt."""
_IGNORED = frozenset({WATCHDOG, TEST_ALERT, PARENT_DOWN})

BY_ALERT = "alert"
BY_TARGET = "target"
SORT_COUNT = "count"
SORT_TOTAL = "total"
SORT_TYPICAL = "typical"
SORTS = (SORT_COUNT, SORT_TOTAL, SORT_TYPICAL)


@dataclass(frozen=True)
class Row:
    """Eine Zeile der Rangliste: eine Alarmart oder ein Ziel."""

    name: str
    kind: str
    """Bei einem Ziel das Label, aus dem es kommt (``server`` …); sonst leer."""
    count: int
    total: timedelta
    """Dauer aller Alarme zusammen, nur der Teil im Zeitraum."""
    typical: timedelta
    """Median der vollen Dauer eines Alarms."""
    open: int
    others: int
    """Alarmart: Zahl der Ziele. Ziel: Zahl der Alarmarten."""
    main: str
    """Alarmart: das Ziel mit den meisten Alarmen. Ziel: die häufigste Alarmart."""


def span_text(value: timedelta) -> str:
    """Dauer in höchstens zwei Einheiten: „45 min“, „3 h 05 min“, „2 Tage 4 h“."""
    minutes = max(int(value.total_seconds()), 0) // 60
    if minutes < 1:
        return "unter 1 min"
    if minutes < 60:
        return f"{minutes} min"
    hours, rest = divmod(minutes, 60)
    if hours < 48:
        return f"{hours} h {rest:02d} min"
    days, hours = divmod(hours, 24)
    return f"{days} Tage {hours} h"


def _target(alert: Alert) -> tuple[str, str]:
    for label in TARGET_LABELS:
        if value := alert.labels.get(label, ""):
            return label, value
    return "", ""


class AlertHistory:
    def __init__(self, database: Database, silences: Callable[[], Sequence[Silence]]) -> None:
        """``silences`` liest die Stummschaltungen; gefragt wird nur, wenn ein Alarm eine hat."""
        self._db = database
        self._silences = silences
        self._store = SettingsStore(database)

    def observe(self, alerts: Iterable[Alert], now: datetime) -> None:
        """Ein Lauf mit **allen** aktiven Alarmen: Neues anlegen, Bestehendes auffrischen, Fehlendes
        beenden, Altes löschen."""
        seen = {
            a.fingerprint: a
            for a in alerts
            if a.fingerprint and a.starts_at is not None and a.name not in _IGNORED
        }
        planned: set[str] = set()
        if any(a.silenced_by for a in seen.values()):
            planned = {s.id for s in self._silences() if s.scope is not None}
        stamp = to_db_timestamp(now)
        if self._store.meta(SINCE_KEY) is None:
            self._store.set_meta(SINCE_KEY, stamp)
        with self._db.transaction() as conn:
            rows = conn.execute(
                "SELECT id, fingerprint, last_seen FROM alert_history WHERE ended_at IS NULL"
            ).fetchall()
            known: dict[str, int] = {}
            for row in rows:
                alert, last_seen = seen.get(row["fingerprint"]), from_db_timestamp(row["last_seen"])
                recent = now - last_seen <= GAP
                if alert is None and recent:
                    continue  # vielleicht nur ein Neustart; der nächste Lauf sieht wieder nach
                if alert is not None and (
                    recent or (alert.starts_at is not None and alert.starts_at <= last_seen)
                ):
                    known[row["fingerprint"]] = row["id"]
                    continue
                conn.execute(
                    "UPDATE alert_history SET ended_at = last_seen WHERE id = ?", (row["id"],)
                )
            for fingerprint, alert in seen.items():
                reported = int(
                    alert.state != "unprocessed"  # der Alertmanager hat ihn noch nicht bewertet
                    and not alert.inhibited_by
                    and planned.isdisjoint(alert.silenced_by)
                )
                if fingerprint in known:
                    conn.execute(
                        "UPDATE alert_history SET last_seen = ?, reported = MAX(reported, ?)"
                        " WHERE id = ?",
                        (stamp, reported, known[fingerprint]),
                    )
                    continue
                kind, target = _target(alert)
                conn.execute(
                    "INSERT INTO alert_history (fingerprint, alertname, severity, target_kind,"
                    " target, team, started_at, last_seen, reported)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        fingerprint,
                        alert.name,
                        alert.severity,
                        kind,
                        target,
                        alert.labels.get(TEAM_LABEL, "").strip(),
                        to_db_timestamp(min(alert.starts_at or now, now)),
                        stamp,
                        reported,
                    ),
                )
            conn.execute("DELETE FROM alert_history WHERE ended_at IS NOT NULL AND reported = 0")
            conn.execute(
                "DELETE FROM alert_history WHERE ended_at < ?",
                (to_db_timestamp(now - timedelta(days=KEEP_DAYS)),),
            )


@dataclass(frozen=True)
class Entry:
    alertname: str
    severity: str
    target_kind: str
    target: str
    started_at: datetime
    ended_at: datetime
    """Ende, bei einem laufenden Alarm der letzte Lauf."""
    open: bool


class AlertStatistics:
    """Liest den Verlauf; ein auf Teams Eingeschränkter bekommt nur seine Zeilen (teamscope)."""

    def __init__(self, database: Database) -> None:
        self._db = database

    def recorded_since(self) -> datetime | None:
        raw = SettingsStore(self._db).meta(SINCE_KEY)
        return from_db_timestamp(raw) if raw else None

    def entries(self, since: datetime, severity: str = "") -> list[Entry]:
        """Gemeldete Alarme, die nach ``since`` noch liefen, auch wenn sie früher begannen."""
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT alertname, severity, target_kind, target, started_at, last_seen, ended_at"
                " FROM alert_history WHERE reported = 1 AND last_seen > ?"
                " AND (? = '' OR severity = ?)",
                (to_db_timestamp(since), severity, severity),
            ).fetchall()
        return [
            Entry(
                r["alertname"],
                r["severity"],
                r["target_kind"],
                r["target"],
                from_db_timestamp(r["started_at"]),
                from_db_timestamp(r["ended_at"] or r["last_seen"]),
                r["ended_at"] is None,
            )
            for r in rows
        ]


def ranking(entries: Iterable[Entry], since: datetime, by: str, sort: str) -> list[Row]:
    """Rangliste der Alarmarten oder der Ziele, das Meiste zuerst. Alarme ohne Ziel (etwa aus dem
    Betrieb des Portals) stehen nur unter den Alarmarten."""
    groups: defaultdict[tuple[str, str], list[Entry]] = defaultdict(list)
    for entry in entries:
        if by == BY_ALERT:
            groups[("", entry.alertname)].append(entry)
        elif entry.target:
            groups[(entry.target_kind, entry.target)].append(entry)
    rows = []
    for (kind, name), items in groups.items():
        others = Counter(e.target if by == BY_ALERT else e.alertname for e in items)
        others.pop("", None)
        rows.append(
            Row(
                name=name,
                kind=kind,
                count=len(items),
                total=sum((e.ended_at - max(e.started_at, since) for e in items), timedelta()),
                typical=timedelta(
                    seconds=median((e.ended_at - e.started_at).total_seconds() for e in items)
                ),
                open=sum(e.open for e in items),
                others=len(others),
                main=max(others, key=lambda key: (others[key], key)) if others else "",
            )
        )
    first = {
        SORT_TOTAL: lambda r: (r.total, r.count),
        SORT_TYPICAL: lambda r: (r.typical, r.count),
    }.get(sort, lambda r: (r.count, r.total))
    rows.sort(key=lambda r: r.name.casefold())
    rows.sort(key=first, reverse=True)
    return rows
