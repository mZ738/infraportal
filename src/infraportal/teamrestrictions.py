"""Einschränkung je Sachgebiet (Migration 134): der Schalter und die eine Stelle, die daraus
ableitet, ob ein Benutzer eingeschränkt ist.

Bis Migration 133 trug jeder Benutzer den Schalter selbst (``users.teams_restricted``). Jetzt
trägt ihn das Sachgebiet: Tabelle ``team_restrictions`` hat eine Zeile je eingeschränktem
Sachgebiet, ohne Zeile ist es offen. Neue Sachgebiete sind offen.

Die Regel („offenes Sachgebiet gewinnt“):

- Ein Benutzer ist eingeschränkt, wenn er mindestens ein Sachgebiet hat und **alle** seine
  Sachgebiete eingeschränkt sind. Dann sieht er die Einträge genau seiner Sachgebiete.
- Ist eines seiner Sachgebiete offen, sieht er alles.
- Ohne Sachgebiet ist niemand eingeschränkt; es zählen allein die Rollen.
- Admins sind nie eingeschränkt.

Abgeleitet wird das an einer Stelle, :func:`restricted_sql`. Jede Abfrage, die wissen muss, ob
ein Benutzer eingeschränkt ist, setzt diesen Ausdruck ein (``repository.py`` für Sitzung und
Benutzerliste, dazu die Empfänger von Benachrichtigungen, Berichten und Alarmen). Was die
Einschränkung dann bewirkt, steht unverändert in ``teamscope.py``.

Sachgebiete werden hier wie in ``teamscope.py`` mit ``COLLATE NOCASE`` verglichen.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Mapping

from .db import Database, to_db_timestamp, utc_now


def restricted_sql(alias: str = "u") -> str:
    """SQL-Ausdruck (1 oder 0): Ist der Benutzer der Zeile ``alias`` aus ``users`` auf seine
    Sachgebiete eingeschränkt? ``alias`` ist ein fester Name aus dem Code, nie eine Eingabe."""
    return (
        f"(CASE WHEN {alias}.role != 'admin'"  # noqa: S608 - fester Ausdruck
        f" AND EXISTS (SELECT 1 FROM user_teams own_ WHERE own_.user_id = {alias}.id)"
        f" AND NOT EXISTS (SELECT 1 FROM user_teams own_ WHERE own_.user_id = {alias}.id"
        " AND NOT EXISTS (SELECT 1 FROM team_restrictions limit_"
        " WHERE limit_.team = own_.team COLLATE NOCASE)) THEN 1 ELSE 0 END)"
    )


def _name(team: str) -> str:
    return " ".join(team.split())


def rename(conn: sqlite3.Connection, old: str, new: str) -> None:
    """Ein umbenanntes Sachgebiet behält seinen Schalter (in der Transaktion des Umbenennens).
    Vergleich in Python: NOCASE kennt nur ASCII."""
    key = old.casefold()
    rows = conn.execute("SELECT team, set_at, set_by FROM team_restrictions").fetchall()
    for row in rows:
        if row["team"].casefold() != key or row["team"] == new:
            continue
        conn.execute("DELETE FROM team_restrictions WHERE team = ?", (row["team"],))
        conn.execute(
            "INSERT OR IGNORE INTO team_restrictions (team, set_at, set_by) VALUES (?, ?, ?)",
            (new, row["set_at"], row["set_by"]),
        )


class TeamRestrictions:
    def __init__(self, database: Database) -> None:
        self._db = database

    def all(self) -> tuple[str, ...]:
        """Die eingeschränkten Sachgebiete, sortiert."""
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT team FROM team_restrictions ORDER BY team COLLATE NOCASE"
            ).fetchall()
        return tuple(row["team"] for row in rows)

    def is_restricted(self, team: str) -> bool:
        key = _name(team).casefold()
        return any(name.casefold() == key for name in self.all())

    def save(self, wanted: Mapping[str, bool], actor: str = "") -> list[str]:
        """Setzt den Schalter der genannten Sachgebiete; andere bleiben. Liefert je geändertem
        Sachgebiet eine Zeile fürs Änderungsprotokoll („Name: eingeschränkt“ oder „Name: offen“)."""
        changed: list[str] = []
        now = to_db_timestamp(utc_now())
        with self._db.transaction() as conn:
            current = {
                row["team"].casefold(): row["team"]
                for row in conn.execute("SELECT team FROM team_restrictions")
            }
            for team, restricted in wanted.items():
                name = _name(team)
                if not name:
                    continue
                stored = current.get(name.casefold())
                if restricted and stored is None:
                    conn.execute(
                        "INSERT INTO team_restrictions (team, set_at, set_by) VALUES (?, ?, ?)",
                        (name, now, actor),
                    )
                    current[name.casefold()] = name
                    changed.append(f"{name}: eingeschränkt")
                elif not restricted and stored is not None:
                    conn.execute("DELETE FROM team_restrictions WHERE team = ?", (stored,))
                    del current[name.casefold()]
                    changed.append(f"{name}: offen")
        return changed


def limited(teams: Iterable[str], restricted: Iterable[str]) -> bool:
    """Dieselbe Regel für eine Vorschau in Python: Wäre ein Nicht-Admin mit diesen
    Sachgebieten eingeschränkt, wenn genau ``restricted`` eingeschränkt sind?"""
    keys = {name.casefold() for name in restricted}
    own = [_name(team).casefold() for team in teams if _name(team)]
    return bool(own) and all(key in keys for key in own)
