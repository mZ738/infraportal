"""Änderungsprotokoll: wer hat wann von wo was getan. Nie Passwörter oder Formularinhalte."""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from . import auditchain
from .db import Database, from_db_timestamp, to_db_timestamp, utc_now

logger = logging.getLogger(__name__)

_MAX_TEXT = 200
_PRUNE_EVERY_SECONDS = 3600
ACTOR_API = "API-Token"
API_CLIENT_KEY = "api_client"
"""Seit 4.0.0: Unter diesem Schlüssel legt die Token-Prüfung der API den Namen des Clients im
Zustand der Anfrage ab (``scope["state"]``)."""
ACTOR_CLI = "Kommandozeile"
"""Seit 3.70.2: Akteur der Konto-Befehle von ``python -m infraportal``, gefolgt vom Konto des
Betriebssystems in Klammern."""

_lost = 0
_lost_lock = threading.Lock()


def lost_entries() -> int:
    """Seit 3.70.2: Einträge, die dieser Prozess seit dem Start nicht schreiben konnte."""
    return _lost


def _count_lost() -> None:
    global _lost
    with _lost_lock:
        _lost += 1


def write(
    conn: sqlite3.Connection,
    actor: str,
    ip: str,
    action: str,
    *,
    target: str = "",
    outcome: str = "ok",
) -> None:
    """Schreibt einen Eintrag in der laufenden Transaktion ``conn``; Fehler gehen nach oben."""
    conn.execute(
        "INSERT INTO audit_log (at, actor, ip, action, target, outcome) VALUES (?, ?, ?, ?, ?, ?)",
        (
            to_db_timestamp(utc_now()),
            actor[:_MAX_TEXT],
            ip[:_MAX_TEXT],
            action[:_MAX_TEXT],
            target[:_MAX_TEXT],
            outcome[:_MAX_TEXT],
        ),
    )
    # Seit 3.67.0 mit Hash-Kette (auditchain.py): hängt den neuen Eintrag und alles noch
    # Ausstehende davor an die Kette.
    auditchain.seal(conn)


@dataclass
class Pending:
    """Seit 3.70.2: Eintrag einer Aktion, den die Aktion selbst in ihrer
    Transaktion schreibt (``write_pending``). Scheitert sie, rollt der Eintrag mit zurück;
    gelingt sie, steht er sicher im Protokoll."""

    actor: str
    ip: str
    action: str
    target: str = ""
    written: bool = False
    at_commit: bool = False
    """Seit 3.71.0: Den Eintrag schreibt die erste Schreibtransaktion im Block vor ihrem
    COMMIT von selbst (``Database.before_commit``), nicht nur ein ausdrücklicher Aufruf von
    ``write_pending``."""


_PENDING: ContextVar[Pending | None] = ContextVar("audit_pending", default=None)


@contextmanager
def pending(entry: Pending) -> Iterator[Pending]:
    """Macht ``entry`` für die Aktionen im Block zum ausstehenden Eintrag."""
    token = _PENDING.set(entry)
    try:
        yield entry
    finally:
        _PENDING.reset(token)


def _write_pending_at_commit(conn: sqlite3.Connection) -> None:
    entry = _PENDING.get()
    if entry is not None and entry.at_commit:
        write_pending(conn)


def write_pending(conn: sqlite3.Connection) -> None:
    """Schreibt den ausstehenden Eintrag (falls einer da ist) in die Transaktion ``conn``."""
    entry = _PENDING.get()
    if entry is None or entry.written:
        return
    write(conn, entry.actor, entry.ip, entry.action, target=entry.target)
    entry.written = True


@dataclass(frozen=True)
class AuditFilter:
    """Filter der Seite Änderungsprotokoll (seit 1.24.0). Leere Felder filtern nicht.

    ``since``/``until`` sind Zeitpunkte in UTC; ``until`` ist ausschließlich. ``text`` sucht als
    Teiltreffer in Aktion und Ziel, ohne Groß-/Kleinschreibung.
    """

    actor: str = ""
    named: tuple[str, ...] = ()
    """Weitere Benutzernamen neben ``actor``: wer den gesuchten Anzeigenamen trägt."""
    since: datetime | None = None
    until: datetime | None = None
    outcome: str = ""
    text: str = ""

    def where(self) -> tuple[str, list[object]]:
        clauses: list[str] = []
        parameters: list[object] = []
        if self.actor:
            actors = (self.actor, *self.named)
            marks = ", ".join("?" * len(actors))
            clauses.append(f"actor COLLATE NOCASE IN ({marks})")
            parameters.extend(actors)
        if self.since is not None:
            clauses.append("at >= ?")
            parameters.append(to_db_timestamp(self.since))
        if self.until is not None:
            clauses.append("at < ?")
            parameters.append(to_db_timestamp(self.until))
        if self.outcome:
            clauses.append("outcome = ?")
            parameters.append(self.outcome)
        if self.text:
            pattern = "%" + _like_escape(self.text) + "%"
            clauses.append("(action LIKE ? ESCAPE '\\' OR target LIKE ? ESCAPE '\\')")
            parameters.extend((pattern, pattern))
        return (" WHERE " + " AND ".join(clauses) if clauses else ""), parameters


def _like_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


@dataclass(frozen=True)
class AuditEntry:
    at: datetime
    actor: str
    ip: str
    action: str
    target: str
    outcome: str


AUDIT_IP_KEY = "audit_ip"
AUDIT_RECORDED_KEY = "audit_recorded"


def api_actor(request: Any) -> str:
    """Akteur eines Aufrufs der API: „API-Token: <Client>“ (seit 4.0.0). Bis 3.x
    hieß er für jedes Skript „API-Token“. Ohne geprüftes Token bleibt es dabei."""
    client = request.scope.get("state", {}).get(API_CLIENT_KEY)
    return f"{ACTOR_API}: {client}" if client else ACTOR_API


def note(
    request: Any,
    audit: AuditLog | None,
    actor: str,
    action: str,
    *,
    target: str = "",
    outcome: str = "ok",
) -> None:
    """Fachlicher Eintrag einer Anwendung (seit 1.41.0), z. B. „Zertifikat löschen“.

    Markiert die Anfrage, damit die zentrale Prüfung (AccessGuard) nicht zusätzlich Methode und
    Pfad festhält. Die Adresse des Clients hat der AccessGuard im Zustand der Anfrage abgelegt.
    """
    if audit is None:
        return
    state = request.scope.setdefault("state", {})
    ip = state.get(AUDIT_IP_KEY) or (request.client.host if request.client else "")
    audit.record(actor, ip, action, target=target, outcome=outcome)
    state[AUDIT_RECORDED_KEY] = True


class AuditLog:
    def __init__(self, database: Database, *, retention_days: int | None = 365) -> None:
        """``retention_days=None`` löscht nie: für Einträge außerhalb des laufenden Portals, die
        die eingestellte Aufbewahrung nicht kennen."""
        self._db = database
        self._retention = None if retention_days is None else timedelta(days=retention_days)
        # Seit 3.71.0: Ausstehende Einträge mit ``at_commit`` landen in der Transaktion
        # der Aktion. Ohne AuditLog an der Datenbank schreibt niemand sie, wie bei ``note``.
        database.before_commit(_write_pending_at_commit)
        self._next_prune = 0.0

    def record(
        self, actor: str, ip: str, action: str, *, target: str = "", outcome: str = "ok"
    ) -> None:
        """Hält ein Ereignis fest; ein Fehler dabei darf die eigentliche Aktion nie stören."""
        now = utc_now()
        try:
            with self._db.transaction() as conn:
                write(conn, actor, ip, action, target=target, outcome=outcome)
                if self._retention is not None and time.monotonic() >= self._next_prune:
                    self._next_prune = time.monotonic() + _PRUNE_EVERY_SECONDS
                    auditchain.prune(conn, to_db_timestamp(now - self._retention))
        except sqlite3.Error as exc:
            # Seit 3.70.2 gezählt (Messwert portal_audit_entries_lost): Die Hash-Kette zeigt
            # einen nie geschriebenen Eintrag nicht als Lücke.
            _count_lost()
            logger.warning("Protokolleintrag %s nicht geschrieben: %s", action, type(exc).__name__)

    def entries(
        self,
        *,
        actor: str = "",
        limit: int = 200,
        offset: int = 0,
        filters: AuditFilter | None = None,
    ) -> list[AuditEntry]:
        """Die neuesten zuerst, auf Wunsch gefiltert (``actor`` allein wie bis 1.23.0)."""
        where, parameters = (filters or AuditFilter(actor=actor)).where()
        # where stammt aus AuditFilter (nur Konstanten, Werte über Platzhalter).
        query = "SELECT at, actor, ip, action, target, outcome FROM audit_log" + where  # noqa: S608
        query += " ORDER BY id DESC LIMIT ? OFFSET ?"
        with self._db.connect() as conn:
            rows = conn.execute(query, (*parameters, limit, offset)).fetchall()
        return [
            AuditEntry(
                at=from_db_timestamp(row["at"]),
                actor=row["actor"],
                ip=row["ip"],
                action=row["action"],
                target=row["target"],
                outcome=row["outcome"],
            )
            for row in rows
        ]

    def count(self, filters: AuditFilter) -> int:
        where, parameters = filters.where()
        with self._db.connect() as conn:
            sql = "SELECT COUNT(*) FROM audit_log" + where  # noqa: S608 - siehe entries
            return conn.execute(sql, parameters).fetchone()[0]

    def verify(self) -> auditchain.Verdict:
        """Seit 3.67.0: Hash-Kette nachrechnen, auf einem festen Stand der Datenbank."""
        with self._db.read_snapshot() as conn:
            return auditchain.verify(conn)

    def outcomes(self) -> list[str]:
        """Vorkommende Ergebnisse für die Auswahl im Filter."""
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT DISTINCT outcome FROM audit_log ORDER BY outcome"
            ).fetchall()
        return [row[0] for row in rows if row[0]]


ACTOR_SYSTEM = "System"
# Liegt in app_settings, damit es keine Schemaänderung braucht; die Seite Einstellungen kennt den
# Schlüssel nicht und zeigt ihn nie.
_VERSION_KEY = "PORTAL_RUNNING_VERSION"


def _version_tuple(version: str) -> tuple[int, ...] | None:
    parts = version.split(".")
    return tuple(int(part) for part in parts) if all(part.isdigit() for part in parts) else None


def note_version(database: Database, version: str) -> str | None:
    """Trägt beim Start einen Versionswechsel ins Änderungsprotokoll ein; sonst nichts.

    Gibt den Eintrag zurück, wenn es einen gab. Die Datenbank muss migriert sein. Seit
    2026-12-17 liest und schreibt eine Schreibtransaktion (BEGIN IMMEDIATE): Von zwei gleichzeitig
    startenden Prozessen sieht der zweite die neue Version und trägt nichts ein.
    """
    with database.transaction() as conn:
        row = conn.execute(
            "SELECT value FROM app_settings WHERE key = ?", (_VERSION_KEY,)
        ).fetchone()
        previous = row["value"] if row else None
        if previous == version:
            return None
        if previous is None:
            # Erster Start mit dieser Funktion: Gibt es schon Benutzer, ist es ein Update von einer
            # Version, die ihre Nummer noch nicht festhielt.
            has_users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] > 0
            action, target = (
                ("Update", f"auf {version}") if has_users else ("Installation", version)
            )
        else:
            old, new = _version_tuple(previous), _version_tuple(version)
            older = old is not None and new is not None and new < old
            action = "Wechsel auf ältere Version" if older else "Update"
            target = f"{previous} → {version}"
        conn.execute(
            "INSERT OR REPLACE INTO app_settings (key, value, updated_at, updated_by)"
            " VALUES (?, ?, ?, ?)",
            (_VERSION_KEY, version, to_db_timestamp(utc_now()), ACTOR_SYSTEM),
        )
    AuditLog(database, retention_days=None).record(ACTOR_SYSTEM, "", action, target=target)
    logger.info("%s: %s", action, target)
    return f"{action} {target}"


def remember_previous_version(database: Database, version: str) -> None:
    """Für die Sicherung vor einem Update: die bisherige Version festhalten, falls noch keine
    bekannt ist. So nennt der erste Start danach beide Nummern. Ein älteres Schema ohne die
    Tabelle stört nicht."""
    try:
        with database.transaction() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO app_settings (key, value, updated_at, updated_by)"
                " VALUES (?, ?, ?, ?)",
                (_VERSION_KEY, version, to_db_timestamp(utc_now()), ACTOR_SYSTEM),
            )
    except sqlite3.Error as exc:
        logger.warning("Bisherige Version nicht festgehalten: %s", type(exc).__name__)


def record_before_update(database: Database, action: str, target: str) -> None:
    """Eintrag des Befehls ``backup --before-update`` in die Datenbank der bisherigen Version.

    Deren Schema kann älter sein als der Code: Vor 3.67.0 (Migration 100) fehlt die Hash-Kette.
    Dann steht der Eintrag ohne Hash da und kommt beim ersten Start mit dem neuen Schema an die
    Kette, wie Einträge aus einer Migration. Ohne Tabelle ``audit_log`` (sehr alte Schemata)
    unterbleibt er; die Sicherung selbst hängt nie davon ab.
    """
    with database.connect() as conn:
        chained = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'audit_chain'"
        ).fetchone()
    if chained:
        AuditLog(database, retention_days=None).record(ACTOR_SYSTEM, "", action, target=target)
        return
    try:
        with database.transaction() as conn:
            conn.execute(
                "INSERT INTO audit_log (at, actor, ip, action, target, outcome)"
                " VALUES (?, ?, '', ?, ?, 'ok')",
                (to_db_timestamp(utc_now()), ACTOR_SYSTEM, action[:_MAX_TEXT], target[:_MAX_TEXT]),
            )
    except sqlite3.Error as exc:
        logger.warning("Protokolleintrag %s nicht festgehalten: %s", action, type(exc).__name__)
