"""Benannte Lese-Abfragen des Firewall-Managements für andere Anwendungen.

Seit 3.71.0: Die Tabelle ``servers`` gehört dem Firewall-Management.
Wer ihre Daten in einer anderen Anwendung braucht, bekommt eine Funktion von hier, statt die
Tabelle selbst abzufragen. Die Tabelle gibt es auch, wenn die Anwendung ausgeschaltet ist.
Hier stehen nur lesende Funktionen; geschrieben wird über ``repository.py``.
"""

from __future__ import annotations

from ..db import Database


def products_by_team(database: Database) -> list[tuple[str, str]]:
    """Je Server mit Sachgebiet und Produkten: (Sachgebiet, Produkte wie eingetragen, mehrere
    mit Komma)."""
    with database.connect() as conn:
        rows = conn.execute(
            "SELECT team, products FROM servers WHERE products != '' AND team != ''"
        ).fetchall()
    return [(str(row["team"]), str(row["products"])) for row in rows]
