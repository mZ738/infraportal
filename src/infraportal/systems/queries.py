"""Benannte Lese-Abfragen der Anwendung „Server / Systeme“ für andere Anwendungen.

Seit 3.71.0: Wer aus einer anderen Anwendung Daten eines Systems
braucht, ruft eine Funktion hier auf, statt die Tabellen selbst abzufragen. Hier stehen nur
lesende Funktionen; geschrieben wird über ``repository.py``.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..db import Database


def system_names(database: Database) -> dict[int, str]:
    """Name je System; Eingeschränkte bekommen nur die ihrer Teams."""
    with database.connect() as conn:
        return {row["id"]: row["name"] for row in conn.execute("SELECT id, name FROM systems")}


@dataclass(frozen=True, slots=True)
class WindowsReport:
    """Ein Windows-System, das seine Dienste und Aufgaben schon gemeldet hat."""

    id: int
    name: str
    fqdn: str
    last_report_at: str
    tasks_reported: bool


def windows_reports(database: Database) -> dict[int, WindowsReport]:
    with database.connect() as conn:
        return {
            row["id"]: WindowsReport(
                row["id"],
                row["name"],
                row["fqdn"],
                row["last_report_at"],
                bool(row["tasks_reported"]),
            )
            for row in conn.execute(
                "SELECT id, name, fqdn, last_report_at, tasks_reported FROM systems"
                " WHERE os_family = 'windows' AND report_count > 0"
            )
        }


@dataclass(frozen=True, slots=True)
class ServerDefaults:
    """Was ein System zur Vorbelegung beiträgt; ohne Eintrag als Server sind die Angaben leer."""

    name: str
    team: str
    products: str
    applications: str


def server_defaults(database: Database, system_id: int) -> ServerDefaults | None:
    """Name des Systems und Sachgebiet, Produkte, Anwendungen seines Servers; None, wenn es das
    System nicht gibt."""
    with database.connect() as conn:
        row = conn.execute(
            "SELECT y.name, s.team, s.products, s.applications FROM systems y"
            " LEFT JOIN servers s ON s.system_id = y.id WHERE y.id = ?",
            (system_id,),
        ).fetchone()
    if row is None:
        return None
    return ServerDefaults(
        name=row["name"],
        team=row["team"] or "",
        products=row["products"] or "",
        applications=row["applications"] or "",
    )
