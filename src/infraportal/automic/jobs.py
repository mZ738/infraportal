"""Automic: die Jobs aus den gespeicherten Läufen, und einen Job löschen.

Ein Objekt gibt es im Portal nur als Name an seinen Läufen. Wer es löscht, weil es in Automic
abgeschaltet ist, entfernt diese Läufe, die Tageswerte (``history.py``) und die Markierung
„geklärt“: Ohne Läufe gibt es weder Fehler noch Hänger, keinen gelernten Takt und damit keinen
Alarm. ``automic_deleted`` sorgt dafür,
dass der nächste Abruf dieselben Läufe nicht wieder anlegt (``AutomicRepository.store``). Ein
später aktivierter Lauf legt das Objekt wieder an.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from .. import teamscope
from ..db import Database, from_db_timestamp, to_db_timestamp
from .evaluate import Evaluation

FAILED, OVERDUE, UNUSUAL, ABSENT = "failed", "overdue", "unusual", "absent"
FINDING_TITLES = {
    FAILED: "fehlgeschlagen",
    OVERDUE: "läuft zu lange",
    UNUSUAL: "ungewöhnliche Laufzeit",
    ABSENT: "bleibt aus",
}
MAX_JOBS = 100
"""So viele Jobs löscht eine Aktion höchstens; ein Versehen bleibt überschaubar."""


@dataclass(frozen=True)
class Job:
    name: str
    type: str
    runs: int
    last: datetime
    open: int
    """Läufe ohne Ende nach dem Stand des letzten Abrufs."""


def findings(result: Evaluation) -> dict[str, list[str]]:
    """Objektname → was gerade gemeldet wird (Schlüssel aus ``FINDING_TITLES``)."""
    found: dict[str, list[str]] = {}
    for key, names in (
        (FAILED, [run.name for run in result.failed]),
        (OVERDUE, [item.run.name for item in result.overdue]),
        (UNUSUAL, [item.run.name for item in result.unusual]),
        (ABSENT, [job.name for job in result.absent]),
    ):
        for name in names:
            keys = found.setdefault(name, [])
            if key not in keys:
                keys.append(key)
    return found


def ordered(jobs: Iterable[Job], found: Mapping[str, Sequence[str]]) -> list[Job]:
    """Jobs mit Befund zuerst, sonst nach Name."""
    return sorted(jobs, key=lambda job: (job.name not in found, job.name.casefold()))


class JobStore:
    def __init__(self, database: Database) -> None:
        self._db = database

    def all(self, types: Sequence[str]) -> list[Job]:
        """Jobs mit gespeicherten Läufen; ein auf Teams Eingeschränkter bekommt nur seine."""
        if not types:
            return []
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT name, MAX(type) AS type, COUNT(*) AS runs, MAX(activation_time) AS last,"  # noqa: S608 - feste Spalten und Platzhalter
                " SUM(end_time IS NULL) AS open FROM automic_runs"
                f" WHERE type IN ({', '.join('?' for _ in types)}) GROUP BY name",
                list(types),
            ).fetchall()
        return [
            Job(
                name=row["name"],
                type=row["type"],
                runs=row["runs"],
                last=from_db_timestamp(row["last"]),
                open=row["open"],
            )
            for row in rows
        ]

    def find(self, names: Iterable[str], types: Sequence[str]) -> list[Job]:
        """Die genannten Jobs, soweit es sie gibt und der Benutzer sie sieht."""
        wanted = set(names)
        return [job for job in ordered(self.all(types), {}) if job.name in wanted]

    @teamscope.unrestricted()
    def delete(self, name: str, *, now: datetime) -> int:
        """Entfernt den Job samt Tageswerten und „geklärt“; Zahl der Läufe, 0 = gab es nicht.

        Ob der Benutzer den Job sieht, prüft der Aufrufer (``find``): Die gefilterte Sicht auf
        die Läufe lässt sich nicht beschreiben, deshalb läuft das Löschen ohne Einschränkung."""
        with self._db.transaction() as conn:
            last = conn.execute(
                "SELECT MAX(activation_time) AS m FROM automic_runs WHERE name = ?", (name,)
            ).fetchone()["m"]
            if last is None:
                return 0
            conn.execute(
                "INSERT INTO automic_deleted (name, deleted_until, last_activation)"
                " VALUES (?, ?, ?) ON CONFLICT(name) DO UPDATE SET"
                " deleted_until = excluded.deleted_until,"
                " last_activation = excluded.last_activation",
                # Die Uhr von Automic kann vorgehen: Kein gelöschter Lauf darf zurückkommen.
                (name, max(last, to_db_timestamp(now)), last),
            )
            conn.execute("DELETE FROM automic_cleared WHERE name = ?", (name,))
            conn.execute("DELETE FROM automic_job_days WHERE name = ?", (name,))
            return conn.execute("DELETE FROM automic_runs WHERE name = ?", (name,)).rowcount
