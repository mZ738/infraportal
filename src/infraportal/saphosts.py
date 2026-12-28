"""SAP-Systeme und ihre Server (seit 3.69.0): wo die HANA-Datenbanken eines Systems laufen.

Das Skript ``hana-abfrage.py`` meldet je Datenbank den Host (``sap_databases.host``). Gehört der
Name eindeutig zu einem Server in „Server / Systeme“, hängt das SAP-System von diesem Server ab:

- die Seite „Abhängigkeiten“ zeigt es unter dem Server,
- fällt der Server oder einer seiner Vorgänger aus, schweigen die Alarme des SAP-Systems
  (Unterdrückung im Alertmanager, ``monitoring/correlation.py``).

Gelesen wird direkt aus beiden Tabellen; so braucht weder die Anwendung SAP die Server noch
umgekehrt. Ohne eine der beiden Anwendungen gibt es die Tabellen trotzdem (Migrationen laufen
immer), sie sind dann nur leer.
"""

from __future__ import annotations

from dataclasses import dataclass

from .db import Database
from .hostnames import short_name


@dataclass(frozen=True)
class SapHost:
    sap_system_id: int
    sid: str
    database: str
    host: str
    system_id: int | None
    """Server im Portal; None, wenn der Host keinem Server eindeutig zugeordnet ist."""
    system: str


def links(database: Database) -> list[SapHost]:
    """Je SAP-Datenbank mit gemeldetem Host: der Server, nach SID und Datenbank sortiert."""
    with database.connect() as conn:
        rows = conn.execute(
            "SELECT s.id AS sap_id, s.sid, d.label, d.host FROM sap_databases d"
            " JOIN sap_systems s ON s.id = d.system_id WHERE d.host <> ''"
            " ORDER BY s.sid COLLATE NOCASE, d.label COLLATE NOCASE"
        ).fetchall()
        servers = conn.execute("SELECT id, name FROM systems").fetchall()
    exact = {row["name"].casefold(): (row["id"], row["name"]) for row in servers}
    short: dict[str, list[tuple[int, str]]] = {}
    for row in servers:
        short.setdefault(short_name(row["name"]).casefold(), []).append((row["id"], row["name"]))
    found: list[SapHost] = []
    for row in rows:
        host = row["host"].strip()
        match = exact.get(host.casefold())
        if match is None:
            candidates = short.get(short_name(host).casefold(), [])
            match = candidates[0] if len(candidates) == 1 else None
        found.append(
            SapHost(
                row["sap_id"],
                row["sid"],
                row["label"],
                host,
                match[0] if match else None,
                match[1] if match else "",
            )
        )
    return found


def servers_by_sid(found: list[SapHost]) -> dict[str, tuple[str, ...]]:
    """SID → Namen der Server, auf denen seine Datenbanken laufen (ohne Dopplungen)."""
    result: dict[str, list[str]] = {}
    for item in found:
        if item.system_id is not None and item.system not in result.setdefault(item.sid, []):
            result[item.sid].append(item.system)
    return {sid: tuple(names) for sid, names in result.items() if names}
