"""Anmerkungen zu einem Bericht: ein von Hand geschriebener Text je Bericht, Zeitraum und Team.

Reiner Text, höchstens :data:`MAX_TEXT` Zeichen. Eine Anmerkung mit Teamfilter sehen
Eingeschränkte nur zu ihren eigenen Teams, eine ohne Filter gar nicht: Sie gilt dem Bericht über
alle Teams und kann fremde nennen (``teamscope.TEAM_TABLES``; schreiben verhindern dort Trigger).
"""

from __future__ import annotations

import sqlite3
import unicodedata
from dataclasses import dataclass
from datetime import datetime, tzinfo

from .. import people, teamscope
from ..db import Database, from_db_timestamp, to_db_timestamp, utc_now
from ..fielderrors import FormError
from .kinds import Kind
from .period import Period

MAX_TEXT = 1000


class NoteChangedError(Exception):
    """Die Anmerkung hat sich geändert, seit das Formular geöffnet wurde."""


@dataclass(frozen=True)
class Note:
    text: str
    updated_at: datetime
    updated_by: str
    """Benutzername; angezeigt wird der Name dazu."""

    @property
    def stamp(self) -> str:
        """Fassung für das Formular: So merkt das Speichern eine fremde Änderung."""
        return to_db_timestamp(self.updated_at)

    def printed(self, database: Database, zone: tzinfo) -> tuple[str, str]:
        """Text und „Name, Zeitpunkt“ für die PDF-Datei."""
        name = people.names(database).text(self.updated_by)
        return self.text, f"{name}, {self.updated_at.astimezone(zone):%d.%m.%Y %H:%M}"


def clean_text(raw: str) -> str:
    """Der Text aus dem Formular: einheitliche Zeilenumbrüche, keine Steuerzeichen."""
    text = "\n".join(line.rstrip() for line in raw.replace("\t", " ").splitlines())
    text = "".join(
        char for char in text if char == "\n" or unicodedata.category(char) != "Cc"
    ).strip()
    if not text:
        raise FormError.one("text", "Bitte einen Text eingeben.")
    if len(text) > MAX_TEXT:
        raise FormError.one("text", f"Höchstens {MAX_TEXT} Zeichen, eingegeben sind {len(text)}.")
    return text


def writable(team: str) -> bool:
    """Eingeschränkte schreiben nur zu einem ihrer Teams, nie zum Bericht über alle."""
    return teamscope.allows(team) if team else teamscope.current() is None


class NoteStore:
    def __init__(self, database: Database) -> None:
        self._db = database

    def get(self, kind: Kind, period: Period, team: str) -> Note | None:
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT text, updated_at, updated_by FROM report_notes"
                " WHERE report = ? AND period = ? AND team = ?",
                (kind.key, period.key, team),
            ).fetchone()
        if row is None:
            return None
        return Note(row["text"], from_db_timestamp(row["updated_at"]), row["updated_by"])

    def save(
        self, kind: Kind, period: Period, team: str, text: str, username: str, seen: str
    ) -> None:
        """``seen``: Fassung im Formular, leer für eine neue Anmerkung."""
        key = (kind.key, period.key, team)
        with self._db.transaction() as conn:
            self._check(conn, key, seen)
            conn.execute(
                "INSERT INTO report_notes (report, period, team, text, updated_at, updated_by)"
                " VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (report, period, team) DO UPDATE SET"
                " text = excluded.text, updated_at = excluded.updated_at,"
                " updated_by = excluded.updated_by",
                (*key, text, to_db_timestamp(utc_now()), username),
            )

    def delete(self, kind: Kind, period: Period, team: str, seen: str) -> None:
        key = (kind.key, period.key, team)
        with self._db.transaction() as conn:
            self._check(conn, key, seen)
            conn.execute(
                "DELETE FROM report_notes WHERE report = ? AND period = ? AND team = ?", key
            )

    @staticmethod
    def _check(conn: sqlite3.Connection, key: tuple[str, str, str], seen: str) -> None:
        row = conn.execute(
            "SELECT updated_at FROM report_notes WHERE report = ? AND period = ? AND team = ?", key
        ).fetchone()
        if (row["updated_at"] if row else "") != seen:
            raise NoteChangedError
