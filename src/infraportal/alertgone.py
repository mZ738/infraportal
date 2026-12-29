"""Alarme, deren Gegenstand im Portal gelöscht ist: Sie verschwinden sofort aus der Anzeige.

Prometheus wertet minütlich aus, der Alertmanager hält einen Alarm bis zur nächsten Auswertung.
Bis dahin stünde ein gelöschter Automic-Job oder eine gelöschte gemeldete Prüfung noch in der
Alarmliste und auf der Startseite. Das Modul gehört zu keiner Anwendung, weil beide Seiten es
brauchen und das Monitoring Automic nicht kennt.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from typing import Protocol

from . import teamscope
from .db import Database

AUTOMIC_JOB_ALERTS = frozenset(
    {
        "AutomicJobFehler",
        "AutomicJobLaeuftZuLange",
        "AutomicJobLaeuftLaengerAlsSonst",
        "AutomicJobKuerzerAlsSonst",
        "AutomicJobBleibtAus",
    }
)
REPORTED_CHECK_ALERTS = frozenset({"PruefungMeldetFehler", "PruefungVeraltet"})


class _Alert(Protocol):
    @property
    def name(self) -> str: ...

    @property
    def labels(self) -> Mapping[str, str]: ...


def without_gone[T: _Alert](database: Database, alerts: Sequence[T]) -> list[T]:
    """Die Alarme ohne die gelöschter Jobs und Prüfungen."""
    jobs = {a.labels.get("name", "") for a in alerts if a.name in AUTOMIC_JOB_ALERTS}
    checks = {a.labels.get("id", "") for a in alerts if a.name in REPORTED_CHECK_ALERTS}
    if not jobs and not checks:
        return list(alerts)
    # Ob es den Eintrag noch gibt, hängt nicht daran, wer fragt.
    with teamscope.unrestricted(), database.connect() as conn:
        gone_jobs = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM automic_deleted WHERE NOT EXISTS"
                " (SELECT 1 FROM automic_runs WHERE automic_runs.name = automic_deleted.name)"
            )
        }
        known = {str(row[0]) for row in conn.execute("SELECT id FROM push_checks")}
    gone_checks: Collection[str] = {check for check in checks if check.isdigit()} - known
    return [
        alert
        for alert in alerts
        if not (alert.name in AUTOMIC_JOB_ALERTS and alert.labels.get("name", "") in gone_jobs)
        and not (alert.name in REPORTED_CHECK_ALERTS and alert.labels.get("id", "") in gone_checks)
    ]
