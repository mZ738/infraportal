"""CPU- und Speicherauslastung je Server (seit 3.60.0).

Jede Abfrage und jeder kurze Lauf liefert zwei Zähler seit dem Start des Servers (Leerlaufzeit
aller Prozessoren und die Zeit dazu) sowie den verfügbaren Arbeitsspeicher. Aus zwei Läufen
rechnet das Portal die mittlere CPU-Auslastung dazwischen: ``1 - Leerlauf/Zeit``. Eine Stichprobe
läse vor allem die Last der Abfrage selbst. Den Verlauf hält Prometheus; hier steht nur der
letzte Stand.

Die Schwellen der Alarme gelten für alle Server (Verwaltung → Monitoring); je Server lassen sie
sich überschreiben oder die Überwachung der Auslastung abschalten.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta

from ..db import Database, from_db_timestamp, to_db_timestamp

MAX_WINDOW = timedelta(hours=2)
"""Liegen zwei Läufe weiter auseinander, entsteht kein Mittelwert: Ein Mittel über einen Tag
(nur volle Abfragen, kurzer Lauf aus) sagt nichts über die Last von jetzt."""
FRESH = timedelta(hours=1)
"""So lange gilt ein Stand als aktuell; ältere Werte gehen nicht mehr an Prometheus."""
_MAX_COUNTER = 2**62

CPU = "cpu"
MEMORY = "memory"
WARNING = "warning"
CRITICAL = "critical"


@dataclass(frozen=True)
class LoadReading:
    """Was ein Lauf gelesen hat; None = nicht lesbar."""

    cpu_idle: int | None = None
    cpu_total: int | None = None
    memory_total: int | None = None
    memory_available: int | None = None

    @property
    def empty(self) -> bool:
        return self.cpu_total is None and self.memory_available is None


def _counter(raw: object, field: str) -> int | None:
    if raw is None or raw == "":
        return None
    if isinstance(raw, bool) or not isinstance(raw, int | str):
        raise ValueError(f"{field}: ganze Zahl erwartet")
    text = str(raw).strip()
    if not text.isdigit() or int(text) > _MAX_COUNTER:
        raise ValueError(f"{field}: ganze Zahl erwartet")
    return int(text)


def parse_load(raw: object) -> LoadReading | None:
    """Teil ``load`` einer Meldung; None, wenn er fehlt (älteres Skript)."""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError("load: Objekt erwartet")
    idle = _counter(raw.get("cpu_idle"), "load.cpu_idle")
    total = _counter(raw.get("cpu_total"), "load.cpu_total")
    if idle is None or total is None:
        idle = total = None
    memory_total = _counter(raw.get("memory_total"), "load.memory_total")
    available = _counter(raw.get("memory_available"), "load.memory_available")
    if not memory_total or available is None:
        memory_total = available = None
    elif available > memory_total:
        available = memory_total
    reading = LoadReading(idle, total, memory_total, available)
    return None if reading.empty else reading


@dataclass(frozen=True)
class Limits:
    """Schwellen in Prozent: CPU-Auslastung über, freier Arbeitsspeicher unter."""

    cpu_warn: int
    cpu_critical: int
    memory_warn: int
    memory_critical: int


@dataclass(frozen=True)
class Load:
    """Letzter Stand eines Servers samt seinen eigenen Schwellen."""

    cpu_ratio: float | None = None
    cpu_window_seconds: int | None = None
    memory_total: int | None = None
    memory_available: int | None = None
    checked_at: datetime | None = None
    off: bool = False
    cpu_warn: int | None = None
    cpu_critical: int | None = None
    memory_warn: int | None = None
    memory_critical: int | None = None

    @property
    def memory_ratio(self) -> float | None:
        """Verfügbarer Anteil des Arbeitsspeichers (0 bis 1)."""
        if not self.memory_total or self.memory_available is None:
            return None
        return self.memory_available / self.memory_total

    @property
    def cpu_percent(self) -> int | None:
        return None if self.cpu_ratio is None else round(self.cpu_ratio * 100)

    @property
    def memory_percent(self) -> int | None:
        ratio = self.memory_ratio
        return None if ratio is None else round(ratio * 100)

    @property
    def memory_text(self) -> str:
        """„3,2 von 8,0 GB“ für die Seite des Servers."""
        if not self.memory_total or self.memory_available is None:
            return ""

        def gb(value: int) -> str:
            return f"{value / 1024**3:.1f}".replace(".", ",")

        return f"{gb(self.memory_available)} von {gb(self.memory_total)} GB"

    @property
    def cpu_window_minutes(self) -> int | None:
        if self.cpu_window_seconds is None:
            return None
        return max(1, round(self.cpu_window_seconds / 60))

    @property
    def own_limits(self) -> bool:
        return any(
            value is not None
            for value in (self.cpu_warn, self.cpu_critical, self.memory_warn, self.memory_critical)
        )

    def fresh(self, now: datetime) -> bool:
        return self.checked_at is not None and now - self.checked_at <= FRESH

    def limits(self, defaults: Limits) -> Limits:
        """Die Schwellen dieses Servers: eigene, wo gesetzt, sonst die Vorgabe.

        Kritisch ist nie milder als die Warnung, auch wenn nur eine der beiden eigen ist.
        """
        cpu_warn = self.cpu_warn if self.cpu_warn is not None else defaults.cpu_warn
        cpu_critical = self.cpu_critical if self.cpu_critical is not None else defaults.cpu_critical
        memory_warn = self.memory_warn if self.memory_warn is not None else defaults.memory_warn
        memory_critical = (
            self.memory_critical if self.memory_critical is not None else defaults.memory_critical
        )
        return Limits(
            cpu_warn,
            max(cpu_critical, cpu_warn),
            memory_warn,
            min(memory_critical, memory_warn),
        )


def cpu_ratio(
    previous: tuple[int, int, datetime] | None, idle: int, total: int, now: datetime
) -> tuple[float, int] | None:
    """Mittlere Auslastung zwischen zwei Zählerständen und die Länge des Fensters in Sekunden.

    None ohne früheren Stand, nach einem Neustart (die Zähler beginnen neu), bei stehender Zeit
    oder wenn die Läufe zu weit auseinanderliegen.
    """
    if previous is None:
        return None
    old_idle, old_total, old_at = previous
    window = now - old_at
    if window <= timedelta(0) or window > MAX_WINDOW:
        return None
    if total <= old_total or idle < old_idle:
        return None
    busy = 1 - (idle - old_idle) / (total - old_total)
    return round(min(1.0, max(0.0, busy)), 4), round(window.total_seconds())


def store_load(
    conn: sqlite3.Connection, system_id: int, reading: LoadReading | None, now: datetime
) -> None:
    """Übernimmt, was ein Lauf gelesen hat; was fehlt, bleibt stehen (wie im kurzen Lauf)."""
    if reading is None:
        return
    stamp = to_db_timestamp(now)
    conn.execute("INSERT OR IGNORE INTO system_load (system_id) VALUES (?)", (system_id,))
    if reading.cpu_idle is not None and reading.cpu_total is not None:
        row = conn.execute(
            "SELECT cpu_idle, cpu_total, counter_at FROM system_load WHERE system_id = ?",
            (system_id,),
        ).fetchone()
        previous = None
        if row["cpu_total"] is not None and row["counter_at"]:
            previous = (row["cpu_idle"], row["cpu_total"], from_db_timestamp(row["counter_at"]))
        result = cpu_ratio(previous, reading.cpu_idle, reading.cpu_total, now)
        conn.execute(
            "UPDATE system_load SET cpu_idle = ?, cpu_total = ?, counter_at = ?, cpu_ratio = ?,"
            " cpu_window_seconds = ? WHERE system_id = ?",
            (
                reading.cpu_idle,
                reading.cpu_total,
                stamp,
                result[0] if result else None,
                result[1] if result else None,
                system_id,
            ),
        )
    if reading.memory_available is not None:
        conn.execute(
            "UPDATE system_load SET memory_total = ?, memory_available = ? WHERE system_id = ?",
            (reading.memory_total, reading.memory_available, system_id),
        )
    conn.execute("UPDATE system_load SET checked_at = ? WHERE system_id = ?", (stamp, system_id))


def _load(row: sqlite3.Row) -> Load:
    return Load(
        cpu_ratio=row["cpu_ratio"],
        cpu_window_seconds=row["cpu_window_seconds"],
        memory_total=row["memory_total"],
        memory_available=row["memory_available"],
        checked_at=from_db_timestamp(row["checked_at"]) if row["checked_at"] else None,
        off=bool(row["off"]),
        cpu_warn=row["cpu_warn"],
        cpu_critical=row["cpu_critical"],
        memory_warn=row["memory_warn"],
        memory_critical=row["memory_critical"],
    )


_SELECT = (
    "SELECT s.name, l.system_id, l.cpu_ratio, l.cpu_window_seconds, l.memory_total,"
    " l.memory_available, l.checked_at, l.off, l.cpu_warn, l.cpu_critical, l.memory_warn,"
    " l.memory_critical FROM system_load l JOIN systems s ON s.id = l.system_id"
)


class LimitError(ValueError):
    """Eigene Schwellen eines Servers passen nicht."""


def parse_limit(raw: str, title: str, low: int, high: int) -> int | None:
    """Feld des Formulars: leer = Vorgabe, sonst eine ganze Zahl im Bereich."""
    text = raw.strip()
    if not text:
        return None
    if not text.isdigit() or not low <= int(text) <= high:
        raise LimitError(f"{title}: leer oder {low} bis {high}")
    return int(text)


class LoadStore:
    def __init__(self, database: Database) -> None:
        self._db = database

    def named(self) -> list[tuple[int, str, Load]]:
        """(Nummer, Name, Stand) aller Server mit einer Zeile, für die Messwerte."""
        with self._db.connect() as conn:
            return [
                (row["system_id"], row["name"], _load(row))
                for row in conn.execute(_SELECT + " ORDER BY s.id")
            ]

    def for_system(self, system_id: int) -> Load:
        with self._db.connect() as conn:
            row = conn.execute(_SELECT + " WHERE l.system_id = ?", (system_id,)).fetchone()
        return _load(row) if row is not None else Load()

    def set_limits(
        self,
        system_id: int,
        *,
        off: bool,
        cpu_warn: int | None,
        cpu_critical: int | None,
        memory_warn: int | None,
        memory_critical: int | None,
    ) -> None:
        """Eigene Schwellen eines Servers; None = Vorgabe."""
        if cpu_warn is not None and cpu_critical is not None and cpu_critical < cpu_warn:
            raise LimitError("CPU: kritisch darf nicht unter der Warnung liegen")
        if (
            memory_warn is not None
            and memory_critical is not None
            and memory_critical > memory_warn
        ):
            raise LimitError("Arbeitsspeicher: kritisch darf nicht über der Warnung liegen")
        with self._db.transaction() as conn:
            conn.execute("INSERT OR IGNORE INTO system_load (system_id) VALUES (?)", (system_id,))
            conn.execute(
                "UPDATE system_load SET off = ?, cpu_warn = ?, cpu_critical = ?, memory_warn = ?,"
                " memory_critical = ? WHERE system_id = ?",
                (int(off), cpu_warn, cpu_critical, memory_warn, memory_critical, system_id),
            )
