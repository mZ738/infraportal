"""Was die Anwendung „Automic“ meldet (seit 3.40.0): Fehler, Hänger, Stille, Ausbleiben.

Reine Rechnung über den gespeicherten Läufen, ohne Abruf; dieselben Ergebnisse zeigen die Seiten
und liefern die Messwerte für Prometheus.
"""

from __future__ import annotations

import statistics
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from itertools import pairwise

from ..clearmark import ClearMark
from .config import AutomicSettings
from .repository import AutomicRepository, Run

STATUS_OK = 1900
STATUS_SLEEPING = 1701
STATUS_FAILED = frozenset({1800, 1850, 1851})
"""ENDED_NOT_OK, ENDED_CANCEL (von Hand bzw. mit dem Workflow).

ANNAHME: aus der Doku der Statuscodes (26.1), nicht an einer Instanz geprüft. Beim ersten
echten Fehler gegenprüfen.
"""
STATUS_BLOCKED = frozenset({1560, 1562})
"""ANY_BLOCKED (Annahme wie bei STATUS_FAILED)."""
NO_OVERDUE_TYPES = frozenset({"JSCH"})
"""Zeitpläne laufen absichtlich lange und zählen nie als Hänger."""
RHYTHM_TYPES = ("JOBS", "JOBP")
"""Nur Jobs und Workflows bekommen einen gelernten Takt."""

STATE_OK, STATE_FAILED, STATE_RUNNING, STATE_OTHER = "ok", "failed", "running", "other"
STATE_TITLES = {
    STATE_OK: "beendet",
    STATE_FAILED: "fehlgeschlagen",
    STATE_RUNNING: "läuft",
    STATE_OTHER: "sonstige",
}


def state_of(run: Run) -> str:
    if run.status in STATUS_FAILED or run.status in STATUS_BLOCKED:
        return STATE_FAILED
    if run.end_time is None:
        return STATE_RUNNING
    if run.status == STATUS_OK:
        return STATE_OK
    return STATE_OTHER


@dataclass(frozen=True)
class Overdue:
    run: Run
    elapsed: timedelta
    limit: timedelta
    estimated: bool


@dataclass(frozen=True)
class Absent:
    name: str
    type: str
    last: datetime
    median: timedelta
    threshold: timedelta
    since: timedelta
    agent: str = ""
    """Seit 4.13.0: Agent des letzten bekannten Laufs; darüber gehört der Job zu einem
    Server (``agents.py``)."""


@dataclass(frozen=True)
class Rhythm:
    median: timedelta
    threshold: timedelta


def failed_runs(
    ended: Iterable[Run],
    open_runs: Iterable[Run],
    last_ok: Mapping[str, datetime],
    settings: AutomicSettings,
) -> list[Run]:
    """Gescheiterte und blockierte Läufe der gemeldeten Typen.

    Ein beendeter Fehler bleibt stehen, bis ein später aktivierter Lauf desselben Objekts gelingt
    (oder ``failed_hours`` vorbei sind: ``ended`` reicht nur so weit). Blockierte Läufe bleiben,
    solange sie blockiert sind.
    """
    types = set(settings.types)
    found = [
        run
        for run in ended
        if run.type in types
        and run.status in STATUS_FAILED
        and not (run.name in last_ok and last_ok[run.name] > run.activation_time)
    ]
    found += [run for run in open_runs if run.type in types and run.status in STATUS_BLOCKED]
    return sorted(found, key=lambda run: run.end_time or run.activation_time, reverse=True)


def is_cleared(run: Run, marks: Mapping[str, ClearMark]) -> bool:
    """Seit 3.63.0: Ein beendeter Fehllauf ist geklärt, wenn er bis zur Markierung seines Objekts
    aktiviert wurde. Ein blockierter Lauf ist ein Zustand und lässt sich nicht klären."""
    mark = marks.get(run.name)
    return mark is not None and run.status in STATUS_FAILED and run.activation_time <= mark.until


def limit_of(run: Run, settings: AutomicSettings) -> tuple[timedelta, bool]:
    """(Grenze der Laufzeit, aus der Schätzung): Schätzung mal Faktor, mindestens das Minimum;
    ohne Schätzung die feste Grenze."""
    if run.estimated_runtime > 0:
        seconds = max(
            run.estimated_runtime * settings.overdue_factor, settings.overdue_min_minutes * 60
        )
        return timedelta(seconds=seconds), True
    return timedelta(hours=settings.overdue_hours), False


def overdue_runs(
    open_runs: Iterable[Run], settings: AutomicSettings, now: datetime
) -> list[Overdue]:
    types = set(settings.types)
    found: list[Overdue] = []
    for run in open_runs:
        if (
            run.type not in types
            or run.type in NO_OVERDUE_TYPES
            or run.status == STATUS_SLEEPING
            or run.status in STATUS_BLOCKED
            or run.status in STATUS_FAILED
        ):
            continue
        elapsed = now - (run.start_time or run.activation_time)
        limit, estimated = limit_of(run, settings)
        if elapsed > limit:
            found.append(Overdue(run=run, elapsed=elapsed, limit=limit, estimated=estimated))
    return sorted(found, key=lambda item: item.elapsed, reverse=True)


STATS_RUNS = 30
"""Laufzeitstatistik (seit 3.67.0): so viele gelungene Läufe je Objekt."""
STATS_MIN_RUNS = 10
"""Darunter keine Statistik: Quartile aus weniger Läufen sagen nichts."""
FAR_OUT = 3
"""Tukey: weiter als 3 Quartilsabstände außerhalb der Quartile gilt als weit draußen."""
LONG_MARGIN = 300
"""„Länger als sonst“ erst ab Median plus 5 Minuten: Sekundenjobs schwanken sonst ständig."""
SHORT_MIN_MEDIAN = 120
"""„Kürzer als sonst“ nur für Objekte, die üblicherweise mindestens 2 Minuten laufen."""
KIND_LONG, KIND_SHORT = "lang", "kurz"


@dataclass(frozen=True)
class Profile:
    """Laufzeit eines Objekts aus seinen letzten gelungenen Läufen, in Sekunden."""

    runs: int
    median: float
    q1: float
    q3: float
    upper: float
    lower: float
    """0 = keine Grenze nach unten."""


@dataclass(frozen=True)
class Unusual:
    run: Run
    kind: str
    seconds: int
    profile: Profile


def seconds_of(run: Run) -> int:
    """Laufzeit eines beendeten Laufs: ``runtime`` von Automic, sonst Ende minus Start."""
    if run.runtime > 0:
        return run.runtime
    if run.end_time is not None:
        return max(0, int((run.end_time - (run.start_time or run.activation_time)).total_seconds()))
    return 0


def profile(runs: Sequence[Run]) -> Profile | None:
    """Median und Grenzen aus bis zu ``STATS_RUNS`` gelungenen Läufen, oder ``None``."""
    values = [seconds_of(run) for run in runs[:STATS_RUNS]]
    if len(values) < STATS_MIN_RUNS:
        return None
    q1, median, q3 = statistics.quantiles(values, n=4, method="inclusive")
    spread = q3 - q1
    upper = max(q3 + FAR_OUT * spread, median + LONG_MARGIN)
    lower = min(q1 - FAR_OUT * spread, median / 2) if median >= SHORT_MIN_MEDIAN else 0.0
    return Profile(len(values), median, q1, q3, upper, max(lower, 0.0))


def unusual_runs(
    open_runs: Iterable[Run],
    recent: Mapping[str, Sequence[Run]],
    settings: AutomicSettings,
    now: datetime,
    *,
    skip: Iterable[int] = (),
) -> list[Unusual]:
    """Seit 3.67.0: Läufe, die deutlich länger laufen oder kürzer liefen als sonst.

    Lang: ein offener Lauf über der oberen Grenze seines Objekts (nicht, wenn ihn schon die
    Grenze aus der Schätzung meldet, ``skip``). Kurz: der jüngste gelungene Lauf eines Objekts
    innerhalb von ``failed_hours`` unter der unteren Grenze der Läufe davor.
    """
    types = set(settings.types) - NO_OVERDUE_TYPES
    skipped = set(skip)
    found: list[Unusual] = []
    for run in open_runs:
        if (
            run.type not in types
            or run.run_id in skipped
            or run.status in (STATUS_SLEEPING, *STATUS_BLOCKED, *STATUS_FAILED)
        ):
            continue
        learned = profile(recent.get(run.name, ()))
        elapsed = int((now - (run.start_time or run.activation_time)).total_seconds())
        if learned is not None and elapsed > learned.upper:
            found.append(Unusual(run, KIND_LONG, elapsed, learned))
    window = now - timedelta(hours=settings.failed_hours)
    for runs in recent.values():
        newest = runs[0] if runs else None
        if newest is None or newest.type not in types or (newest.end_time or now) < window:
            continue
        learned = profile(runs[1:])
        taken = seconds_of(newest)
        if learned is not None and learned.lower > 0 and taken < learned.lower:
            found.append(Unusual(newest, KIND_SHORT, taken, learned))
    return sorted(found, key=lambda item: (item.kind, item.run.name))


def rhythm(times: Sequence[datetime], settings: AutomicSettings) -> Rhythm | None:
    """Gelernter Takt eines Jobs, oder ``None``, wenn er zu selten oder zu unregelmäßig läuft.

    Abstand = Median der Abstände zwischen den Aktivierungen; regelmäßig heißt: mindestens
    ``absent_min_runs`` Läufe, Median bis ``absent_max_days`` und Quartilsabstand höchstens
    ``absent_max_spread`` Prozent des Medians.
    """
    unique = sorted(set(times))
    if len(unique) < max(settings.absent_min_runs, 3):
        return None
    gaps = [(later - earlier).total_seconds() for earlier, later in pairwise(unique)]
    median = statistics.median(gaps)
    if median <= 0 or median > settings.absent_max_days * 86400:
        return None
    lower, _middle, upper = statistics.quantiles(gaps, n=4, method="inclusive")
    if (upper - lower) / median * 100 > settings.absent_max_spread:
        return None
    threshold = median * settings.absent_factor + settings.absent_grace_minutes * 60
    return Rhythm(median=timedelta(seconds=median), threshold=timedelta(seconds=threshold))


def absent_jobs(
    activations: Mapping[tuple[str, str], Sequence[datetime]],
    open_runs: Iterable[Run],
    settings: AutomicSettings,
    now: datetime,
) -> tuple[list[Absent], int]:
    """(ausbleibende Jobs, Zahl der Jobs mit gelerntem Takt). Ein Job, der gerade läuft, bleibt
    nicht aus; dauert er zu lange, meldet das die Grenze der Laufzeit."""
    running = {run.name for run in open_runs}
    found: list[Absent] = []
    watched = 0
    for (name, kind), times in activations.items():
        if kind not in RHYTHM_TYPES or kind not in settings.types:
            continue
        learned = rhythm(times, settings)
        if learned is None:
            continue
        watched += 1
        last = max(times)
        since = now - last
        if name not in running and since > learned.threshold:
            found.append(
                Absent(
                    name=name,
                    type=kind,
                    last=last,
                    median=learned.median,
                    threshold=learned.threshold,
                    since=since,
                )
            )
    return sorted(found, key=lambda item: item.since - item.threshold, reverse=True), watched


@dataclass(frozen=True)
class Evaluation:
    now: datetime
    failed: list[Run] = field(default_factory=list)
    cleared: list[Run] = field(default_factory=list)
    """Fehlläufe, die als geklärt markiert sind (seit 3.63.0); sie melden sich nicht."""
    marks: Mapping[str, ClearMark] = field(default_factory=dict)
    overdue: list[Overdue] = field(default_factory=list)
    absent: list[Absent] = field(default_factory=list)
    watched: int = 0
    unusual: list[Unusual] = field(default_factory=list)
    """Seit 3.67.0: Laufzeit weit außerhalb der eigenen Statistik."""
    last_activation: datetime | None = None
    counts: Counter[tuple[str, str]] = field(default_factory=Counter)
    """Läufe der letzten 24 Stunden je (Typ, Zustand), nach Aktivierung."""
    last_hour: Counter[tuple[str, str]] = field(default_factory=Counter)
    """Aktivierungen der letzten Stunde je (Typ, Zustand)."""
    failures_in_a_row: int = 0
    auth_failed: bool = False
    last_success: datetime | None = None
    fetched: bool = False
    """Es gab schon einen gelungenen Abruf; vorher meldet die Anwendung keine Stille."""

    @property
    def silence(self) -> timedelta | None:
        return self.now - self.last_activation if self.last_activation else None


def evaluate(repository: AutomicRepository, settings: AutomicSettings, now: datetime) -> Evaluation:
    open_runs = repository.open_runs()
    ended = repository.ended_since(now - timedelta(hours=settings.failed_hours))
    candidates = {run.name for run in ended if run.status in STATUS_FAILED}
    found = failed_runs(ended, open_runs, repository.last_ok(candidates), settings)
    marks = repository.cleared()
    failed = [run for run in found if not is_cleared(run, marks)]
    cleared = [run for run in found if is_cleared(run, marks)]
    absent, watched = absent_jobs(repository.activations(RHYTHM_TYPES), open_runs, settings, now)
    agents = repository.last_agents(job.name for job in absent)
    absent = [replace(job, agent=agents.get(job.name, "")) for job in absent]
    counts: Counter[tuple[str, str]] = Counter()
    last_hour: Counter[tuple[str, str]] = Counter()
    hour_ago = now - timedelta(hours=1)
    for run in repository.runs_since(now - timedelta(hours=24)):
        state = state_of(run)
        counts[(run.type, state)] += 1
        if run.activation_time >= hour_ago:
            last_hour[(run.type, state)] += 1
    failures, auth = repository.failures_in_a_row()
    success = repository.last_success()
    overdue = overdue_runs(open_runs, settings, now)
    unusual = unusual_runs(
        open_runs,
        repository.recent_ok(STATS_RUNS + 1),
        settings,
        now,
        skip=[item.run.run_id for item in overdue],
    )
    return Evaluation(
        now=now,
        failed=failed,
        cleared=cleared,
        marks=marks,
        overdue=overdue,
        absent=absent,
        watched=watched,
        unusual=unusual,
        last_activation=repository.last_activation(),
        counts=counts,
        last_hour=last_hour,
        failures_in_a_row=failures,
        auth_failed=auth,
        last_success=success.started_at if success else None,
        fetched=success is not None,
    )
