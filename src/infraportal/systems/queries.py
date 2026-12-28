"""Benannte Lese-Abfragen der Anwendung „Server / Systeme“ für andere Anwendungen.

Seit 3.71.0: Wer aus einer anderen Anwendung Daten eines Systems
braucht, ruft eine Funktion hier auf, statt die Tabellen selbst abzufragen. Hier stehen nur
lesende Funktionen; geschrieben wird über ``repository.py``.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..db import Database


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
