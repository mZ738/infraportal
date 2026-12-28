"""Kalender-Abos (seit 3.68.0): ein geheimer Link je Benutzer und Kalender, dazu ICS nach RFC 5545.

Kalenderprogramme (Outlook, Thunderbird, Kalender auf dem Telefon) holen ein Abo ohne Anmeldung
und ohne eigene Kopfzeilen ab. Der Link trägt deshalb einen Schlüssel; gespeichert ist nur sein
SHA-256, angezeigt wird er einmal beim Erzeugen. Abgerufen wird mit den Rechten des Benutzers zum
Zeitpunkt des Abrufs: gesperrt, ohne Zugang zur Anwendung oder mit Pflicht zum Passwortwechsel
liefert der Link nichts, und eine Einschränkung auf Sachgebiete gilt wie in einer Sitzung.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from .db import Database, from_db_timestamp, to_db_timestamp
from .security import hash_token, new_token

FEED_CERTIFICATES = "zertifikate"
FEED_ALL = "alle"
"""Seit dem Kalender des Portals: alle Quellen, die der Benutzer sehen darf (Migration 128)."""
FEEDS = (FEED_CERTIFICATES, FEED_ALL)

_KEY = re.compile(r"^[A-Za-z0-9_-]{20,100}$")

LINK_LABEL = "Im Portal öffnen"
"""Seit 4.13.0: Die Adresse des Objekts steht auch als letzte Zeile in der Beschreibung.
Outlook übernimmt aus einem Termin die ``DESCRIPTION`` als Text, die Eigenschaft ``URL`` führt
seine Umsetzung von iCalendar unter den Eigenschaften eines Termins nicht ([MS-OXCICAL]
2.1.3.1.1.20). Ein Link im Text kommt deshalb in jedem Programm an; ``URL`` bleibt daneben."""


@dataclass(frozen=True)
class FeedState:
    created_at: datetime
    used_at: datetime | None


class CalendarFeeds:
    """Schlüssel der Abos: höchstens einer je Benutzer und Kalender."""

    def __init__(self, database: Database) -> None:
        self._db = database

    def state(self, user_id: int, feed: str) -> FeedState | None:
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT created_at, used_at FROM calendar_feeds WHERE user_id = ? AND feed = ?",
                (user_id, feed),
            ).fetchone()
        if row is None:
            return None
        used = row["used_at"]
        return FeedState(
            from_db_timestamp(row["created_at"]), from_db_timestamp(used) if used else None
        )

    def create(self, user_id: int, feed: str, now: datetime) -> str:
        """Neuer Schlüssel; ein alter verliert damit seine Wirkung. Gibt ihn im Klartext zurück."""
        if feed not in FEEDS:
            raise ValueError(f"Unbekannter Kalender: {feed}")
        plain = new_token()
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT INTO calendar_feeds (user_id, feed, key_hash, created_at)"
                " VALUES (?, ?, ?, ?)"
                " ON CONFLICT (user_id, feed) DO UPDATE SET key_hash = excluded.key_hash,"
                " created_at = excluded.created_at, used_at = NULL",
                (user_id, feed, hash_token(plain), to_db_timestamp(now)),
            )
        return plain

    def revoke(self, user_id: int, feed: str) -> bool:
        with self._db.transaction() as conn:
            return (
                conn.execute(
                    "DELETE FROM calendar_feeds WHERE user_id = ? AND feed = ?", (user_id, feed)
                ).rowcount
                > 0
            )

    def user_for(self, plain: str, feed: str, now: datetime) -> int | None:
        """Benutzer zu einem Schlüssel; merkt sich den Abruf (höchstens einmal je Stunde)."""
        if not _KEY.fullmatch(plain):
            return None
        with self._db.transaction() as conn:
            row = conn.execute(
                "SELECT user_id, used_at FROM calendar_feeds WHERE key_hash = ? AND feed = ?",
                (hash_token(plain), feed),
            ).fetchone()
            if row is None:
                return None
            used = from_db_timestamp(row["used_at"]) if row["used_at"] else None
            if used is None or now - used >= timedelta(hours=1):
                conn.execute(
                    "UPDATE calendar_feeds SET used_at = ? WHERE user_id = ? AND feed = ?",
                    (to_db_timestamp(now), row["user_id"], feed),
                )
        return int(row["user_id"])


# --- ICS (RFC 5545) ------------------------------------------------------------------------


@dataclass(frozen=True)
class AllDayEvent:
    uid: str
    day: date
    summary: str
    description: str = ""
    url: str = ""


def _escape(text: str) -> str:
    """TEXT nach RFC 5545, 3.3.11: Backslash, Semikolon, Komma und Zeilenumbruch maskieren."""
    return (
        text.replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\r\n", "\n")
        .replace("\r", "\n")
        .replace("\n", "\\n")
    )


def _fold(line: str) -> list[str]:
    """Zeilen über 75 Oktette falten (RFC 5545, 3.1), ohne ein UTF-8-Zeichen zu teilen."""
    parts: list[str] = []
    current = ""
    size = 0
    limit = 75
    for char in line:
        width = len(char.encode("utf-8"))
        if size + width > limit:
            parts.append(current)
            current = " "
            size = 1
            limit = 75
        current += char
        size += width
    parts.append(current)
    return parts


def ics_calendar(name: str, events: Iterable[AllDayEvent], now: datetime) -> str:
    """Ein VCALENDAR mit ganztägigen Terminen; Zeilenenden CRLF wie verlangt."""
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Infrastruktur-Portal//Kalender//DE",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        f"X-WR-CALNAME:{_escape(name)}",
        # Hinweis an die Programme, wie oft sie neu laden sollen (nicht genormt, weit verbreitet).
        "REFRESH-INTERVAL;VALUE=DURATION:PT6H",
        "X-PUBLISHED-TTL:PT6H",
    ]
    for event in events:
        lines += [
            "BEGIN:VEVENT",
            f"UID:{event.uid}",
            f"DTSTAMP:{stamp}",
            f"DTSTART;VALUE=DATE:{event.day:%Y%m%d}",
            f"DTEND;VALUE=DATE:{event.day + timedelta(days=1):%Y%m%d}",
            f"SUMMARY:{_escape(event.summary)}",
            "TRANSP:TRANSPARENT",
        ]
        description = event.description
        if event.url.startswith(("https://", "http://")):
            description = f"{description}\n{LINK_LABEL}: {event.url}".lstrip("\n")
        if description:
            lines.append(f"DESCRIPTION:{_escape(description)}")
        if event.url:
            lines.append(f"URL:{event.url}")
        lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    return "".join(part + "\r\n" for line in lines for part in _fold(line))
