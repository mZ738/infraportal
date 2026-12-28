"""SAP: Belegung von Data und Log der HANA und wann sie voll sind (seit 3.67.0).

Das Skript meldet je Datenbank die Zeilen aus ``SYS.M_DISKS`` für DATA und LOG (Größe und
Belegung des Dateisystems). Das Portal merkt sich je Stunde einen Wert und rechnet daraus wie
bei den Laufwerken der Server eine Gerade über die letzten 30 Tage
(``forecast.py``). Voll in weniger als 30 Tagen ist eine Warnung, in weniger als 7
Tagen (bei sicherer Prognose) ein Fehler; das geht als Prüfung „Data und Log“ in die Bewertung
der Datenbank und damit in die Alarme.

System-DB und Tenant liegen oft auf demselben Dateisystem; dann melden beide dieselbe Zahl.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from ..db import from_db_timestamp, to_db_timestamp
from ..forecast import Forecast, Sample, forecast

USAGES = ("DATA", "LOG")
USAGE_TITLES = {"DATA": "Data", "LOG": "Log"}
WINDOW_DAYS = 30
JUMP_PERCENT = 10
WARN_DAYS = 30
BAD_DAYS = 7
KEEP_DAYS = 60
MAX_PATH = 300
LEVEL_OK, LEVEL_WARN, LEVEL_BAD = "ok", "warn", "bad"


@dataclass(frozen=True)
class DiskState:
    usage: str
    path: str
    total: int
    used: int
    forecast: Forecast

    @property
    def title(self) -> str:
        return USAGE_TITLES.get(self.usage, self.usage)

    @property
    def used_percent(self) -> int:
        return round(self.used * 100 / self.total) if self.total else 0

    @property
    def level(self) -> str:
        days = self.forecast.days
        if days is None:
            return LEVEL_OK
        if days < BAD_DAYS and not self.forecast.uncertain:
            return LEVEL_BAD
        return LEVEL_WARN if days < WARN_DAYS else LEVEL_OK


def parse(rows: Sequence[Sequence[str]]) -> list[tuple[str, str, int, int]]:
    """(Art, Pfad, Größe, belegt) aus den Zeilen des Skripts; Unlesbares fällt weg."""
    found: dict[tuple[str, str], tuple[int, int]] = {}
    for _disk, usage, path, total, used in rows:
        kind = usage.strip().upper()
        if kind not in USAGES or not total.isdigit() or not used.isdigit():
            continue
        size, taken = int(total), int(used)
        if size <= 0 or taken > size:
            continue
        found[(kind, path[:MAX_PATH])] = (size, taken)
    return [(kind, path, size, taken) for (kind, path), (size, taken) in sorted(found.items())]


def store(connection, database_id: int, rows: Sequence[Sequence[str]], now: datetime) -> None:
    """Je Stunde ein Messpunkt; ein späterer Bericht derselben Stunde ersetzt ihn."""
    hour = to_db_timestamp(now.replace(minute=0, second=0, microsecond=0))
    connection.executemany(
        "INSERT OR REPLACE INTO sap_disk_samples (database_id, usage, path, at, total_bytes,"
        " used_bytes) VALUES (?, ?, ?, ?, ?, ?)",
        [(database_id, kind, path, hour, size, used) for kind, path, size, used in parse(rows)],
    )
    connection.execute(
        "DELETE FROM sap_disk_samples WHERE at < ?",
        (to_db_timestamp(now - timedelta(days=KEEP_DAYS)),),
    )


def load(connection, since: datetime) -> dict[int, dict[tuple[str, str], list[Sample]]]:
    """Messpunkte je Datenbank und (Art, Pfad), älteste zuerst."""
    found: dict[int, dict[tuple[str, str], list[Sample]]] = {}
    for row in connection.execute(
        "SELECT database_id, usage, path, at, total_bytes, used_bytes FROM sap_disk_samples"
        " WHERE at >= ? ORDER BY at",
        (to_db_timestamp(since),),
    ).fetchall():
        sample = Sample(
            from_db_timestamp(row["at"]),
            row["total_bytes"],
            row["total_bytes"] - row["used_bytes"],
        )
        found.setdefault(row["database_id"], {}).setdefault((row["usage"], row["path"]), []).append(
            sample
        )
    return found


def states(
    rows: Sequence[Sequence[str]], samples: dict[tuple[str, str], list[Sample]], now: datetime
) -> tuple[DiskState, ...]:
    """Stand des letzten Berichts mit Prognose je Data- und Log-Bereich."""
    return tuple(
        DiskState(
            kind,
            path,
            size,
            used,
            forecast(
                samples.get((kind, path), []),
                now,
                window_days=WINDOW_DAYS,
                jump_percent=JUMP_PERCENT,
            ),
        )
        for kind, path, size, used in parse(rows)
    )
