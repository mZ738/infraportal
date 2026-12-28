"""Verfügbarkeitsbericht (seit 3.11.0, Stufe 4): Erreichbarkeit je Server und Tag.

Grundlage ist der Heartbeat beider Wege (Blackbox Exporter, Zulieferer). Einmal je
abgeschlossenem Tag liest das Portal die Minutenwerte aus Prometheus, lässt die Minuten in
Wartung weg und speichert das Ergebnis. Der Bericht reicht damit weiter zurück als Prometheus.

Wartung ist eine Stummschaltung eines Servers, seit 4.6.0 auch aller Server oder der Server eines
Sachgebiets (Seite „Wartung“, ``maintenance_scope.py``). Der Alertmanager löscht abgelaufene
nach einigen Tagen; das Portal spiegelt sie deshalb bei jedem Abgleich. Welche Server zu einem
Sachgebiet gehören, entscheidet sich beim Rechnen (nach Mitternacht), nicht beim Spiegeln.
"""

from __future__ import annotations

import http.client
import json
import logging
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, tzinfo

from ..db import Database, from_db_timestamp, to_db_timestamp, utc_now
from ..integrations.http import open_without_redirect
from ..jobs import JOB_AVAILABILITY, run_periodic
from ..systems.repositories import SystemRepository
from .alertmanager import BundleError, Silence
from .maintenance_scope import SCOPE_SERVER, Scope

logger = logging.getLogger("infraportal.monitoring.availability")
STEP_SECONDS = 60
LOOKBACK_DAYS = 35
"""So weit zurück holt das Portal fehlende Tage nach; Prometheus hält 40 Tage."""
KEEP_DAYS = 800
TICK_SECONDS = 1800
SETTLE = timedelta(minutes=15)
"""Abstand nach Mitternacht: Die letzte Wartung des Tages soll gespiegelt sein."""
MAX_BYTES = 64 * 1024 * 1024
QUERIES = (
    'probe_success{job="blackbox",check="heartbeat"}',
    'portal_probe_success{check="heartbeat"}',
)

Samples = dict[int, dict[int, bool]]
"""System -> Minute (Unixzeit) -> erreichbar."""
RangeQuery = Callable[[str, int, int], list[dict]]


@dataclass(frozen=True)
class Window:
    server: str
    """Name des Servers; leer bei einer Wartung aller Server oder eines Sachgebiets."""
    starts_at: datetime
    ends_at: datetime
    scope: str = SCOPE_SERVER
    """Seit 4.6.0: server, all oder team (``maintenance_scope.py``)."""
    team: str = ""

    def covers(self, server: str, team: str) -> bool:
        """Gilt die Wartung für diesen Server mit diesem Sachgebiet?"""
        return Scope(self.scope, server=self.server, team=self.team).covers(server, team)


@dataclass(frozen=True)
class Availability:
    system_id: int
    server: str
    samples: int
    """Gemessene Minuten außerhalb der Wartung."""
    up: int
    maintenance: int
    """Minuten in Wartung, die nicht zählen."""
    days: int

    @property
    def percent(self) -> float | None:
        return 100 * self.up / self.samples if self.samples else None

    @property
    def down(self) -> int:
        return self.samples - self.up


def maintenance_window(silence: Silence) -> Window | None:
    """Eine Wartung ist eine Stummschaltung nur nach dem Server, seit 4.6.0 auch nach allen
    Servern oder den Servern eines Sachgebiets; Quittierungen sind es nicht."""
    target = silence.scope
    if target is None or not silence.starts_at or not silence.ends_at:
        return None
    if silence.ends_at <= silence.starts_at:
        return None
    return Window(target.server, silence.starts_at, silence.ends_at, target.kind, target.team)


def day_bounds(day: date, zone: tzinfo) -> tuple[datetime, datetime]:
    """Beginn und Ende eines Kalendertags der Anzeige-Zeitzone (23 bis 25 Stunden)."""
    start = datetime.combine(day, time(), zone)
    return start, datetime.combine(day + timedelta(days=1), time(), zone)


def prometheus_range(url: str, headers: dict[str, str] | None, timeout: float = 60) -> RangeQuery:
    def query(expression: str, start: int, end: int) -> list[dict]:
        body = urllib.parse.urlencode(
            {"query": expression, "start": start, "end": end, "step": STEP_SECONDS}
        ).encode()
        request = urllib.request.Request(  # noqa: S310 - Adresse aus der Installation
            f"{url.rstrip('/')}/api/v1/query_range", data=body, headers=headers or {}
        )
        try:
            with open_without_redirect(request, timeout=timeout) as response:
                raw = response.read(MAX_BYTES + 1)
        except urllib.error.HTTPError as exc:
            with exc:  # schließt die Fehlerantwort (Python 3.14+ warnt sonst)
                raise BundleError(f"Prometheus antwortet mit HTTP {exc.code}") from None
        except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
            raise BundleError(f"Prometheus nicht erreichbar ({type(exc).__name__})") from None
        if len(raw) > MAX_BYTES:
            raise BundleError("Antwort von Prometheus zu groß")
        try:
            data = json.loads(raw)
        except ValueError:
            raise BundleError("Antwort von Prometheus nicht lesbar") from None
        if not isinstance(data, dict) or data.get("status") != "success":
            raise BundleError("Prometheus meldet einen Fehler")
        result = (data.get("data") or {}).get("result")
        return result if isinstance(result, list) else []

    return query


def collect_day(query: RangeQuery, start: datetime, end: datetime) -> Samples:
    """Minutenwerte beider Wege; meldet mehr als einer, gilt erreichbar, sobald einer es sagt."""
    found: Samples = {}
    first, last = int(start.timestamp()), int(end.timestamp()) - STEP_SECONDS
    for expression in QUERIES:
        for series in query(expression, first, last):
            raw_id = str((series.get("metric") or {}).get("server_id", ""))
            if not (raw_id.isascii() and raw_id.isdigit()):
                continue
            minutes = found.setdefault(int(raw_id), {})
            for stamp, value in series.get("values") or ():
                minute = int(stamp)
                minutes[minute] = minutes.get(minute, False) or str(value) == "1"
    return found


def in_maintenance(minute: int, windows: Iterable[Window]) -> bool:
    return any(w.starts_at.timestamp() <= minute < w.ends_at.timestamp() for w in windows)


class AvailabilityRepository:
    def __init__(self, database: Database) -> None:
        self._db = database

    def _servers(self) -> dict[int, tuple[str, str]]:
        """Je System Name und Sachgebiet (seit 4.6.0). Das Sachgebiet ist das des Servers; es
        kommt von der Anwendung Systeme, leer = keins."""
        teams = SystemRepository(self._db).teams()
        with self._db.connect() as conn:
            rows = conn.execute("SELECT id, name FROM systems").fetchall()
        return {r["id"]: (r["name"], teams.get(r["id"], "")) for r in rows}

    # -- Wartung --

    def mirror(self, silences: Sequence[Silence]) -> None:
        with self._db.transaction() as conn:
            for silence in silences:
                window = maintenance_window(silence)
                if window is None:
                    # Vor dem Beginn aufgehoben: Es gab keine Wartung.
                    conn.execute("DELETE FROM maintenance WHERE silence_id = ?", (silence.id,))
                    continue
                conn.execute(
                    "INSERT INTO maintenance (silence_id, server, starts_at, ends_at, scope,"
                    " scope_team) VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (silence_id) DO UPDATE SET"
                    " server = excluded.server, starts_at = excluded.starts_at,"
                    " ends_at = excluded.ends_at, scope = excluded.scope,"
                    " scope_team = excluded.scope_team",
                    (
                        silence.id,
                        window.server,
                        to_db_timestamp(window.starts_at),
                        to_db_timestamp(window.ends_at),
                        window.scope,
                        window.team,
                    ),
                )

    def servers(self) -> dict[int, tuple[str, str]]:
        """Je sichtbarem System Name und Sachgebiet, für den Kalender des Portals."""
        return self._servers()

    def one_off(self, start: datetime, end: datetime) -> list[Window]:
        """Gespiegelte Wartungen, die in ``[start, end)`` beginnen und nicht aus einem
        Wartungsfenster stammen (``maintenance_plan_silences``): die von Hand eingeplanten.
        Stand des letzten Abgleichs mit dem Alertmanager; für den Kalender des Portals.
        Die Tabelle hat keine Spalte, an der die Einschränkung nach Sachgebiet greift:
        Wer sie nutzt, filtert selbst (``web/calendar_sources.py``)."""
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT server, starts_at, ends_at, scope, scope_team FROM maintenance"
                " WHERE starts_at >= ? AND starts_at < ? AND silence_id NOT IN"
                " (SELECT silence_id FROM maintenance_plan_silences) ORDER BY starts_at",
                (to_db_timestamp(start), to_db_timestamp(end)),
            ).fetchall()
        return [
            Window(
                r["server"],
                from_db_timestamp(r["starts_at"]),
                from_db_timestamp(r["ends_at"]),
                r["scope"],
                r["scope_team"],
            )
            for r in rows
        ]

    def windows(self, start: datetime, end: datetime) -> list[Window]:
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT server, starts_at, ends_at, scope, scope_team FROM maintenance"
                " WHERE starts_at < ? AND ends_at > ? ORDER BY starts_at",
                (to_db_timestamp(end), to_db_timestamp(start)),
            ).fetchall()
        return [
            Window(
                r["server"],
                from_db_timestamp(r["starts_at"]),
                from_db_timestamp(r["ends_at"]),
                r["scope"],
                r["scope_team"],
            )
            for r in rows
        ]

    def in_maintenance_now(self, now: datetime) -> list[str]:
        """Namen der Server, die gerade in Wartung sind; seit 4.6.0 auch die, für die eine
        Wartung aller Server oder ihres Sachgebiets läuft."""
        windows = self.windows(now, now + timedelta(seconds=1))
        names = {w.server for w in windows if w.scope == SCOPE_SERVER}
        broad = [w for w in windows if w.scope != SCOPE_SERVER]
        if broad:
            names.update(
                name
                for name, team in self._servers().values()
                if any(w.covers(name, team) for w in broad)
            )
        return sorted(names)

    # -- Tage --

    def missing_days(self, today: date) -> list[date]:
        with self._db.connect() as conn:
            done = {r["day"] for r in conn.execute("SELECT day FROM availability_days")}
        days = [today - timedelta(days=n) for n in range(LOOKBACK_DAYS, 0, -1)]
        return [day for day in days if day.isoformat() not in done]

    def store_day(self, day: date, samples: Samples, windows: Sequence[Window]) -> int:
        stored = 0
        known = self._servers()
        with self._db.transaction() as conn:
            conn.execute("DELETE FROM availability_daily WHERE day = ?", (day.isoformat(),))
            for system_id, minutes in samples.items():
                if system_id not in known:
                    continue
                name, team = known[system_id]
                mine = [w for w in windows if w.covers(name, team)]
                counted = [ok for minute, ok in minutes.items() if not in_maintenance(minute, mine)]
                conn.execute(
                    "INSERT INTO availability_daily (day, system_id, samples, up, maintenance)"
                    " VALUES (?, ?, ?, ?, ?)",
                    (
                        day.isoformat(),
                        system_id,
                        len(counted),
                        sum(counted),
                        len(minutes) - len(counted),
                    ),
                )
                stored += 1
            conn.execute(
                "INSERT INTO availability_days (day) VALUES (?) ON CONFLICT DO NOTHING",
                (day.isoformat(),),
            )
            old = (day - timedelta(days=KEEP_DAYS)).isoformat()
            conn.execute("DELETE FROM availability_daily WHERE day < ?", (old,))
            conn.execute("DELETE FROM availability_days WHERE day < ?", (old,))
            conn.execute("DELETE FROM maintenance WHERE ends_at < ?", (old,))
        return stored

    def months(self) -> list[str]:
        """Monate mit Messwerten (JJJJ-MM), neuester zuerst."""
        with self._db.connect() as conn:
            return [
                r["month"]
                for r in conn.execute(
                    "SELECT DISTINCT substr(day, 1, 7) AS month FROM availability_daily"
                    " ORDER BY month DESC"
                )
            ]

    def month(self, month: str) -> list[Availability]:
        """Bericht eines Monats, die schlechteste Verfügbarkeit zuerst."""
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT a.system_id, s.name, SUM(a.samples) AS samples, SUM(a.up) AS up,"
                " SUM(a.maintenance) AS maintenance, COUNT(*) AS days FROM availability_daily a"
                " JOIN systems s ON s.id = a.system_id WHERE substr(a.day, 1, 7) = ?"
                " GROUP BY a.system_id, s.name",
                (month,),
            ).fetchall()
        found = [
            Availability(
                r["system_id"], r["name"], r["samples"], r["up"], r["maintenance"], r["days"]
            )
            for r in rows
        ]
        found.sort(key=lambda a: (101.0 if a.percent is None else a.percent, a.server))
        return found


def run_due(
    repository: AvailabilityRepository,
    query: RangeQuery,
    zone: tzinfo,
    *,
    now: datetime | None = None,
) -> int:
    """Rechnet fehlende abgeschlossene Tage nach; Zahl der Tage. Ein Fehler lässt den Rest offen."""
    moment = (now or utc_now()) - SETTLE
    days = repository.missing_days(moment.astimezone(zone).date())
    for day in days:
        start, end = day_bounds(day, zone)
        samples = collect_day(query, start, end)
        repository.store_day(day, samples, repository.windows(start, end))
    return len(days)


async def run_availability_scheduler(
    repository: AvailabilityRepository,
    query: Callable[[], RangeQuery],
    zone: tzinfo,
    database: Database | None = None,
) -> None:
    """Fünf Minuten nach dem Start, dann jede halbe Stunde: fehlende Tage nachrechnen. Mit
    ``database`` steht der Lauf auf der Seite Info."""

    def tick() -> int:
        done = run_due(repository, query(), zone)
        if done:
            logger.info("Verfügbarkeit: %d Tag(e) berechnet", done)
        return done

    await run_periodic(
        JOB_AVAILABILITY,
        tick,
        interval=TICK_SECONDS,
        first_delay=300,
        log=logger,
        database=database,
        summary=lambda done: f"{done} Tag(e) berechnet",
        expected=(BundleError,),
    )
