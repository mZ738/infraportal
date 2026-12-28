"""Hash-Kette des Änderungsprotokolls (seit 3.67.0, Migration 100).

Jeder Eintrag trägt ``hash`` = SHA-256 über den Hash des vorigen Eintrags und seine eigenen
Felder samt Nummer. Wer einen Eintrag an der Datenbank vorbei ändert, löscht oder dazwischen
schiebt, bricht die Kette ab dieser Stelle; ``verify`` findet die Stelle.

Trigger in der Datenbank verbieten Ändern und Löschen. Ausnahmen: einmal den fehlenden Hash
setzen (``seal``) und die Aufbewahrung, die nur die ältesten Einträge entfernen darf und den
Hash des letzten entfernten als Anker in ``audit_chain`` ablegt.

Grenze: Die Kette hat keinen geheimen Schlüssel. Wer Schreibzugriff auf die Datei hat und das
Verfahren kennt, kann die Trigger entfernen und die Kette neu berechnen. Sie zeigt Eingriffe
und Fehler an, verhindert sie aber nicht.

Ohne Abhängigkeit auf ``db``, damit die Migration sie nutzen kann.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass

GENESIS = ""
"""Anker einer Kette, aus der noch nichts entfernt wurde."""
_FIELDS = "id, at, actor, ip, action, target, outcome"


TRIGGERS = (
    "CREATE TRIGGER audit_log_unveraenderlich BEFORE UPDATE ON audit_log"
    " WHEN OLD.hash IS NOT NULL OR NEW.hash IS NULL OR NEW.id IS NOT OLD.id"
    " OR NEW.at IS NOT OLD.at OR NEW.actor IS NOT OLD.actor OR NEW.ip IS NOT OLD.ip"
    " OR NEW.action IS NOT OLD.action OR NEW.target IS NOT OLD.target"
    " OR NEW.outcome IS NOT OLD.outcome"
    " BEGIN SELECT RAISE(ABORT, 'Änderungsprotokoll: Einträge lassen sich nicht ändern'); END",
    "CREATE TRIGGER audit_log_nicht_loeschen BEFORE DELETE ON audit_log"
    " WHEN NOT EXISTS (SELECT 1 FROM audit_chain WHERE id = 1 AND pruning = 1"
    " AND OLD.id <= prune_upto)"
    " BEGIN SELECT RAISE(ABORT, 'Änderungsprotokoll: Einträge lassen sich nur über die"
    " Aufbewahrung löschen'); END",
    "CREATE TRIGGER audit_chain_kein_loeschen BEFORE DELETE ON audit_chain"
    " BEGIN SELECT RAISE(ABORT, 'Änderungsprotokoll: Anker der Kette lässt sich nicht"
    " löschen'); END",
)
"""Angelegt im Schritt nach Migration 100 (``migration_step``)."""


def migration_step(conn: sqlite3.Connection) -> None:
    """Migration 100: Bestand versiegeln, dann die Trigger anlegen."""
    seal(conn)
    for statement in TRIGGERS:
        conn.execute(statement)


def entry_hash(previous: str, row: sqlite3.Row | tuple) -> str:
    """Hash eines Eintrags; ``row`` in der Reihenfolge von ``_FIELDS``."""
    payload = json.dumps(list(row), ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(f"{previous}\n{payload}".encode()).hexdigest()


def _anchor(conn: sqlite3.Connection) -> tuple[int, str]:
    row = conn.execute("SELECT anchor_id, anchor_hash FROM audit_chain WHERE id = 1").fetchone()
    return (row[0], row[1]) if row else (0, GENESIS)


def _last(conn: sqlite3.Connection) -> tuple[int, str]:
    row = conn.execute(
        "SELECT id, hash FROM audit_log WHERE hash IS NOT NULL ORDER BY id DESC LIMIT 1"
    ).fetchone()
    return (row[0], row[1]) if row else _anchor(conn)


def seal(conn: sqlite3.Connection) -> int:
    """Hängt alle Einträge ohne Hash hinter dem letzten mit Hash an die Kette (etwa aus einer
    Migration in SQL). Innerhalb einer Schreibtransaktion aufrufen. Gibt die Zahl zurück."""
    last_id, previous = _last(conn)
    rows = conn.execute(
        f"SELECT {_FIELDS} FROM audit_log WHERE id > ? AND hash IS NULL ORDER BY id",  # noqa: S608
        (last_id,),
    ).fetchall()
    for row in rows:
        previous = entry_hash(previous, tuple(row))
        conn.execute("UPDATE audit_log SET hash = ? WHERE id = ?", (previous, row[0]))
    return len(rows)


def prune(conn: sqlite3.Connection, before: str) -> int:
    """Entfernt die Einträge vor ``before`` (Zeitstempel der Datenbank), nur von vorn: bis zum
    letzten Eintrag, der vor der Grenze liegt, ohne Lücke. Merkt sich dessen Hash als Anker."""
    seal(conn)
    row = conn.execute(
        "SELECT MAX(id) FROM audit_log WHERE at < ? AND hash IS NOT NULL", (before,)
    ).fetchone()
    upto = row[0] if row else None
    if upto is None:
        return 0
    anchor = conn.execute("SELECT hash FROM audit_log WHERE id = ?", (upto,)).fetchone()[0]
    conn.execute("UPDATE audit_chain SET pruning = 1, prune_upto = ? WHERE id = 1", (upto,))
    deleted = conn.execute("DELETE FROM audit_log WHERE id <= ?", (upto,)).rowcount
    conn.execute(
        "UPDATE audit_chain SET pruning = 0, prune_upto = 0, anchor_id = ?, anchor_hash = ?"
        " WHERE id = 1",
        (upto, anchor),
    )
    return deleted


@dataclass(frozen=True)
class Verdict:
    ok: bool
    checked: int
    """Geprüfte Einträge mit Hash."""
    pending: int = 0
    """Einträge am Ende, die noch keinen Hash haben (werden beim nächsten Schreiben versiegelt)."""
    broken_id: int | None = None
    """Erster Eintrag, an dem die Kette nicht passt."""
    reason: str = ""
    anchor_id: int = 0


def verify(conn: sqlite3.Connection) -> Verdict:
    """Rechnet die Kette vom Anker an nach."""
    anchor_id, previous = _anchor(conn)
    checked = pending = 0
    for row in conn.execute(f"SELECT {_FIELDS}, hash FROM audit_log ORDER BY id"):  # noqa: S608
        number, stored = row[0], row[7]
        if number <= anchor_id:
            return Verdict(False, checked, 0, number, "Eintrag vor dem Anker", anchor_id)
        if stored is None:
            pending += 1
            continue
        if pending:
            return Verdict(
                False, checked, 0, number, "Eintrag ohne Hash mitten in der Kette", anchor_id
            )
        computed = entry_hash(previous, tuple(row)[:7])
        if computed != stored:
            return Verdict(False, checked, 0, number, "Hash passt nicht", anchor_id)
        # Eine Lücke (gelöschter Eintrag) fällt hier auf: Der Hash hängt am Vorgänger.
        previous = stored
        checked += 1
    return Verdict(True, checked, pending, anchor_id=anchor_id)
