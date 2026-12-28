"""Einrichtungs-Dialog nach der Anmeldung (seit 4.10.0): was wem schon angeboten wurde.

Je Benutzer und Schritt steht eine Zeile in ``user_setup_steps`` (Migration 130). ``run``
ist der Lauf: Alle Schritte, die das Portal bei einer Anmeldung zusammen anbietet, tragen
dieselbe Nummer, und der jüngste Lauf ist der, den die Seiten des Dialogs zeigen. ``shown_at``
steht, sobald die Seite eines Schritts gezeigt wurde. Ein gezeigter Schritt wird nicht von selbst
wieder angeboten, ob er gespeichert oder mit „Später“ übergangen wurde. Bricht jemand vorher ab,
bietet die nächste Anmeldung die noch nicht gezeigten Schritte erneut an.

Welche Schritte für wen gelten, entscheidet die Oberfläche (``web/setup_wizard.py``); hier steht
nur das Gedächtnis.
"""

from __future__ import annotations

from collections.abc import Iterable

from .db import Database, to_db_timestamp, utc_now

WELCOME = "welcome"
TEAM = "team"
"""Sachgebiet anfragen (seit Migration 133, ``teamrequests.py``)."""
DESIGN = "design"
TARGET = "target"
TOKEN = "token"  # noqa: S105 - Name eines Schritts
STEPS = (WELCOME, TEAM, DESIGN, TARGET, TOKEN)
"""Alle Schritte in der Reihenfolge, in der der Dialog sie zeigt."""


def _ordered(steps: Iterable[str]) -> tuple[str, ...]:
    wanted = set(steps)
    return tuple(step for step in STEPS if step in wanted)


class SetupSteps:
    def __init__(self, database: Database) -> None:
        self._db = database

    def shown(self, user_id: int) -> frozenset[str]:
        """Schritte, deren Seite dieser Benutzer schon gesehen hat."""
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT step FROM user_setup_steps WHERE user_id = ? AND shown_at IS NOT NULL",
                (user_id,),
            ).fetchall()
        return frozenset(row[0] for row in rows)

    def offer(self, user_id: int, steps: Iterable[str]) -> tuple[str, ...]:
        """Beginnt einen Lauf mit diesen Schritten und liefert sie in der Reihenfolge des
        Dialogs. Ein Schritt, der schon gezeigt wurde, gilt danach wieder als nicht gezeigt."""
        run = _ordered(steps)
        if not run:
            return run
        now = to_db_timestamp(utc_now())
        with self._db.transaction() as conn:
            number = conn.execute(
                "SELECT COALESCE(MAX(run), 0) + 1 FROM user_setup_steps WHERE user_id = ?",
                (user_id,),
            ).fetchone()[0]
            conn.executemany(
                "INSERT INTO user_setup_steps (user_id, step, run, offered_at, shown_at)"
                " VALUES (?, ?, ?, ?, NULL) ON CONFLICT(user_id, step) DO UPDATE SET"
                " run = excluded.run, offered_at = excluded.offered_at, shown_at = NULL",
                [(user_id, step, number, now) for step in run],
            )
        return run

    def run(self, user_id: int) -> tuple[str, ...]:
        """Die Schritte des jüngsten Laufs; leer, wenn es keinen gab."""
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT step FROM user_setup_steps WHERE user_id = ? AND run ="
                " (SELECT MAX(run) FROM user_setup_steps WHERE user_id = ?)",
                (user_id, user_id),
            ).fetchall()
        return _ordered(row[0] for row in rows)

    def mark_shown(self, user_id: int, step: str) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE user_setup_steps SET shown_at = ? WHERE user_id = ? AND step = ?"
                " AND shown_at IS NULL",
                (to_db_timestamp(utc_now()), user_id, step),
            )

    def forget(self, user_id: int) -> None:
        """„Einrichtung erneut starten“: Nichts gilt mehr als angeboten."""
        with self._db.transaction() as conn:
            conn.execute("DELETE FROM user_setup_steps WHERE user_id = ?", (user_id,))
