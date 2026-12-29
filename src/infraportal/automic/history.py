"""Automic: Tageswerte je Objekt, Erfolgsquote, Ranglisten und „wird langsamer“.

Die Läufe fallen nach der Aufbewahrung weg (``AUTOMIC_KEEP_DAYS``); für Trends bleiben je Objekt
und Tag drei Zahlen und der Median der Laufzeit. Gerechnet wird immer der ganze Tag aus den
gespeicherten Läufen, nie dazugezählt: Derselbe Lauf in mehreren Abrufen ändert nichts.
"""

from __future__ import annotations

import statistics
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, tzinfo

from ..db import Database, from_db_timestamp, to_db_timestamp
from .client import RawRun
from .evaluate import NO_OVERDUE_TYPES, STATUS_FAILED, STATUS_OK, seconds_of
from .repository import Run, read_runs

KEEP_DAY_VALUES = 180
"""So viele Tage bleiben die Tageswerte (mindestens so lange wie die Läufe)."""
RECENT_DAYS, BEFORE_DAYS = 14, 60
"""„Wird langsamer“: die letzten 14 Tage gegen die 60 Tage davor."""
MIN_RECENT, MIN_BEFORE = 3, 5
"""So viele Tage mit gelungenen Läufen braucht der Vergleich auf jeder Seite."""
SLOWER_FACTOR, SLOWER_SECONDS = 1.2, 60
"""Langsamer heißt: mindestens 20 % und mindestens eine Minute mehr."""


@dataclass(frozen=True)
class JobDay:
    day: date
    runs: int
    """Beendete Läufe, auch solche, die weder gelungen noch gescheitert sind."""
    ok: int
    failed: int
    median: float | None
    """Median der Laufzeit der gelungenen Läufe in Sekunden."""


@dataclass(frozen=True)
class Quota:
    """Gelungen und gescheitert in einem Zeitraum."""

    ok: int
    failed: int

    @property
    def judged(self) -> int:
        return self.ok + self.failed

    @property
    def text(self) -> str:
        """„97,5 %“, abgerundet: 100 % steht nur ohne jeden Fehllauf da."""
        if not self.judged:
            return "—"
        tenths = self.ok * 1000 // self.judged
        whole, rest = divmod(tenths, 10)
        return f"{whole},{rest} %" if rest else f"{whole} %"


@dataclass(frozen=True)
class Failing:
    name: str
    type: str
    quota: Quota
    last_day: date
    """Letzter Tag mit einem Fehllauf."""


@dataclass(frozen=True)
class Slower:
    name: str
    before: float
    recent: float

    @property
    def percent(self) -> int:
        return round((self.recent / self.before - 1) * 100) if self.before > 0 else 0


def quota(days: Iterable[JobDay], since: date) -> Quota:
    wanted = [day for day in days if day.day >= since]
    return Quota(sum(day.ok for day in wanted), sum(day.failed for day in wanted))


def slower(name: str, days: Sequence[tuple[date, float]], today: date) -> Slower | None:
    """Vergleicht die Tagesmediane; ``None``, wenn es zu wenige Tage sind oder nichts auffällt."""
    split = today - timedelta(days=RECENT_DAYS)
    start = split - timedelta(days=BEFORE_DAYS)
    recent = [median for day, median in days if day > split]
    before = [median for day, median in days if start < day <= split]
    if len(recent) < MIN_RECENT or len(before) < MIN_BEFORE:
        return None
    found = Slower(name, statistics.median(before), statistics.median(recent))
    if found.recent < max(found.before * SLOWER_FACTOR, found.before + SLOWER_SECONDS):
        return None
    return found


class HistoryStore:
    def __init__(self, database: Database, *, zone: tzinfo = UTC) -> None:
        self._db = database
        self._zone = zone

    def day_of(self, moment: datetime) -> date:
        return moment.astimezone(self._zone).date()

    def _start(self, day: date) -> str:
        return to_db_timestamp(datetime.combine(day, time(), self._zone))

    # -- Schreiben --

    def record(self, runs: Iterable[RawRun], types: Sequence[str]) -> int:
        """Rechnet die Tage der gelesenen Läufe neu; Zahl der geschriebenen Tageswerte.

        Ist die Tabelle leer, kommen alle gespeicherten Läufe dran. Ein Tag, dessen Läufe die
        Aufbewahrung schon zum Teil gelöscht hat, behält den vollständigeren Stand."""
        touched: dict[date, set[str]] = {}
        for run in runs:
            touched.setdefault(self.day_of(run.activation_time), set()).add(run.name)
        written = 0
        with self._db.transaction() as conn:
            if conn.execute("SELECT 1 FROM automic_job_days LIMIT 1").fetchone() is None:
                touched = {}
                for row in conn.execute("SELECT name, activation_time FROM automic_runs"):
                    day = self.day_of(from_db_timestamp(row["activation_time"]))
                    touched.setdefault(day, set()).add(row["name"])
            for day, names in touched.items():
                found: dict[str, list[Run]] = {}
                for run in read_runs(
                    conn,
                    "end_time IS NOT NULL AND activation_time >= ? AND activation_time < ?",
                    (self._start(day), self._start(day + timedelta(days=1))),
                ):
                    if run.name in names and run.type in types:
                        found.setdefault(run.name, []).append(run)
                for name, own in found.items():
                    taken = [seconds_of(run) for run in own if run.status == STATUS_OK]
                    written += conn.execute(
                        "INSERT INTO automic_job_days (name, day, type, runs, ok, failed,"
                        " median_seconds) VALUES (?, ?, ?, ?, ?, ?, ?)"
                        " ON CONFLICT(name, day) DO UPDATE SET type = excluded.type,"
                        " runs = excluded.runs, ok = excluded.ok, failed = excluded.failed,"
                        " median_seconds = excluded.median_seconds"
                        " WHERE excluded.runs >= automic_job_days.runs",
                        (
                            name,
                            day.isoformat(),
                            own[-1].type,
                            len(own),
                            len(taken),
                            sum(run.status in STATUS_FAILED for run in own),
                            statistics.median(taken) if taken else None,
                        ),
                    ).rowcount
        return written

    def purge(self, now: datetime, keep_runs: int) -> int:
        """Entfernt Tageswerte nach ``KEEP_DAY_VALUES`` Tagen."""
        first = self.day_of(now) - timedelta(days=max(KEEP_DAY_VALUES, keep_runs))
        with self._db.transaction() as conn:
            return conn.execute(
                "DELETE FROM automic_job_days WHERE day < ?", (first.isoformat(),)
            ).rowcount

    # -- Lesen --

    def days(self, name: str) -> list[JobDay]:
        """Tageswerte eines Objekts, älteste zuerst."""
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT day, runs, ok, failed, median_seconds FROM automic_job_days"
                " WHERE name = ? ORDER BY day",
                (name,),
            ).fetchall()
        return [
            JobDay(
                date.fromisoformat(row["day"]),
                row["runs"],
                row["ok"],
                row["failed"],
                row["median_seconds"],
            )
            for row in rows
        ]

    def most_failing(self, types: Sequence[str], since: date, limit: int) -> list[Failing]:
        """Objekte mit den meisten Fehlläufen seit ``since``; bei Gleichstand zählt die Quote.

        Nur Objekte mit gespeicherten Läufen: Andere führt das Portal nicht mehr als Job."""
        if not types:
            return []
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT name, MAX(type) AS type, SUM(ok) AS good, SUM(failed) AS bad,"  # noqa: S608 - feste Spalten und Platzhalter
                " MAX(CASE WHEN failed > 0 THEN day END) AS last FROM automic_job_days"
                f" WHERE day >= ? AND type IN ({', '.join('?' for _ in types)})"
                " AND name IN (SELECT name FROM automic_runs)"
                " GROUP BY name HAVING SUM(failed) > 0"
                " ORDER BY bad DESC, good, name LIMIT ?",
                [since.isoformat(), *types, limit],
            ).fetchall()
        return [
            Failing(
                row["name"],
                row["type"],
                Quota(row["good"], row["bad"]),
                date.fromisoformat(row["last"]),
            )
            for row in rows
        ]

    def getting_slower(self, types: Sequence[str], today: date, limit: int) -> list[Slower]:
        """Objekte, deren gelungene Läufe zuletzt deutlich länger dauern, größter Zuwachs zuerst.
        Zeitpläne laufen absichtlich lange und fehlen."""
        wanted = [kind for kind in types if kind not in NO_OVERDUE_TYPES]
        if not wanted:
            return []
        first = today - timedelta(days=RECENT_DAYS + BEFORE_DAYS)
        series: dict[str, list[tuple[date, float]]] = {}
        with self._db.connect() as conn:
            for row in conn.execute(
                "SELECT name, day, median_seconds FROM automic_job_days"  # noqa: S608 - feste Spalten und Platzhalter
                " WHERE day > ? AND median_seconds IS NOT NULL"
                f" AND type IN ({', '.join('?' for _ in wanted)})"
                " AND name IN (SELECT name FROM automic_runs)",
                [first.isoformat(), *wanted],
            ):
                series.setdefault(row["name"], []).append(
                    (date.fromisoformat(row["day"]), row["median_seconds"])
                )
        found = [slower(name, values, today) for name, values in series.items()]
        ranked = sorted(
            (item for item in found if item is not None), key=lambda i: (-i.percent, i.name)
        )
        return ranked[:limit]
