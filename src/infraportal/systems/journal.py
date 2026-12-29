"""Änderungsjournal je Server: was jemand von Hand geändert hat und wann.

Der Verlauf eines Servers (``system_changes``) kennt nur, was sich im gemeldeten Bestand geändert
hat. Hier tragen Benutzer selbst ein, was sie getan haben; die Seite des Servers zeigt beides
zeitlich gemischt. Einträge verschwinden nie von selbst, nur durch Löschen oder mit dem Server.

Ändern und löschen dürfen einen Eintrag die Person, die ihn eingetragen hat, und Admins.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, tzinfo

from starlette.exceptions import HTTPException as StarletteHTTPException

from ..dates import parse_moment
from ..db import Database, from_db_timestamp, to_db_timestamp
from ..fielderrors import Collector
from ..repository import User

KIND_JOURNAL = "journal"
"""``kind`` eines Eintrags neben den Arten der gemeldeten Änderungen (``models.CHANGE_TITLES``)."""
MAX_TEXT = 200
MAX_DETAILS = 4000
MAX_TICKET_REFERENCE = 50
"""Wie die Ticket-Nr. einer Firewall-Regel (``firewall/validation.py``)."""
FIRST_YEAR = 2000


@dataclass(frozen=True)
class JournalInput:
    changed_at: datetime
    text: str
    details: str = ""
    ticket_reference: str = ""


@dataclass(frozen=True)
class JournalEntry(JournalInput):
    id: int = 0
    author_id: int | None = None
    """None: Das Konto gibt es nicht mehr; ändern dürfen den Eintrag dann nur Admins."""
    author: str = ""
    kind: str = KIND_JOURNAL

    def may_change(self, user: User) -> bool:
        """Ob der Benutzer den Eintrag ändern darf. Das Schreibrecht in der Anwendung prüft der
        Aufrufer zusätzlich."""
        return user.is_admin or self.author_id == user.id


def parse_journal(
    at: str,
    text: str,
    details: str,
    ticket_reference: str,
    *,
    zone: tzinfo,
    now: datetime,
    before: JournalEntry | None = None,
) -> JournalInput:
    """Prüft das Formular; FormError nennt alle fehlerhaften Felder.

    ``at`` ist Ortszeit in ``zone``. Steht dort noch der Zeitpunkt von ``before``, bleibt er
    genau, wie er war: In der doppelten Stunde der Zeitumstellung ist der Text nicht eindeutig.
    """
    errors = Collector()
    moment = now
    with errors.field("at"):
        local = parse_moment(at, zone).replace(tzinfo=None)
        if local.year < FIRST_YEAR:
            raise ValueError(f"Der Zeitpunkt liegt vor dem Jahr {FIRST_YEAR}")
        if local > now.astimezone(zone).replace(tzinfo=None):
            raise ValueError("Der Zeitpunkt darf nicht in der Zukunft liegen")
        kept = before.changed_at if before else None
        if kept and kept.astimezone(zone).replace(tzinfo=None, second=0) == local:
            moment = kept
        else:
            moment = local.replace(tzinfo=zone).astimezone(UTC)
    line = " ".join(text.split())
    with errors.field("text"):
        if not line:
            raise ValueError("Bitte angeben, was geändert wurde")
        if len(line) > MAX_TEXT:
            raise ValueError(f"Höchstens {MAX_TEXT} Zeichen")
    more = details.replace("\r\n", "\n").replace("\r", "\n").strip()
    with errors.field("details"):
        if len(more) > MAX_DETAILS:
            raise ValueError(f"Höchstens {MAX_DETAILS} Zeichen")
    ticket = " ".join(ticket_reference.split())
    with errors.field("ticket_reference"):
        if len(ticket) > MAX_TICKET_REFERENCE:
            raise ValueError(f"Höchstens {MAX_TICKET_REFERENCE} Zeichen")
    errors.raise_if_any()
    return JournalInput(moment, line, more, ticket)


_SELECT = (
    "SELECT id, happened_at, text, details, ticket_reference, author_id, author FROM system_journal"
)


def _entry(row) -> JournalEntry:
    return JournalEntry(
        changed_at=from_db_timestamp(row["happened_at"]),
        text=row["text"],
        details=row["details"],
        ticket_reference=row["ticket_reference"],
        id=row["id"],
        author_id=row["author_id"],
        author=row["author"],
    )


def _require(changed: int) -> None:
    """404, wenn der Eintrag inzwischen gelöscht ist. In der Transaktion aufgerufen, damit auch
    der Eintrag im Änderungsprotokoll mit zurückrollt."""
    if not changed:
        raise StarletteHTTPException(status_code=404)


class JournalStore:
    def __init__(self, database: Database) -> None:
        self._db = database

    def for_system(self, system_id: int) -> list[JournalEntry]:
        """Alle Einträge eines Servers, jüngste Änderung zuerst."""
        with self._db.connect() as conn:
            rows = conn.execute(
                f"{_SELECT} WHERE system_id = ? ORDER BY happened_at DESC, id DESC", (system_id,)
            ).fetchall()
        return [_entry(row) for row in rows]

    def get(self, system_id: int, entry_id: int) -> JournalEntry | None:
        with self._db.connect() as conn:
            row = conn.execute(
                f"{_SELECT} WHERE id = ? AND system_id = ?", (entry_id, system_id)
            ).fetchone()
        return _entry(row) if row else None

    def add(self, system_id: int, entry: JournalInput, user: User) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT INTO system_journal (system_id, happened_at, text, details,"
                " ticket_reference, author_id, author) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    system_id,
                    to_db_timestamp(entry.changed_at),
                    entry.text,
                    entry.details,
                    entry.ticket_reference,
                    user.id,
                    user.username,
                ),
            )

    def update(self, entry_id: int, entry: JournalInput) -> None:
        """Ändert den Eintrag; wer ihn eingetragen hat, bleibt stehen."""
        with self._db.transaction() as conn:
            done = conn.execute(
                "UPDATE system_journal SET happened_at = ?, text = ?, details = ?,"
                " ticket_reference = ? WHERE id = ?",
                (
                    to_db_timestamp(entry.changed_at),
                    entry.text,
                    entry.details,
                    entry.ticket_reference,
                    entry_id,
                ),
            )
            _require(done.rowcount)

    def delete(self, entry_id: int) -> None:
        with self._db.transaction() as conn:
            done = conn.execute("DELETE FROM system_journal WHERE id = ?", (entry_id,))
            _require(done.rowcount)
