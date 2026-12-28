"""Neuigkeiten des Portals: kurze Beiträge über Neuerungen, je Thema.

Ein Thema ist „Portal allgemein“ (:data:`GENERAL`) oder eine Anwendung des Portals. Admins
schreiben, ändern und löschen; ein Beitrag ohne ``published_at`` ist ein Entwurf und nur für
Admins sichtbar. Alle anderen sehen veröffentlichte Beiträge zu „Portal allgemein“ und zu den
Anwendungen, die sie öffnen dürfen (dieselbe Prüfung wie für die Kacheln der Startseite:
eingeschaltet und ``User.can_use``). Das gilt für Liste, Leiste und Zähler gleich, weil alle drei
über :func:`scope_of` und dieselbe Bedingung lesen.

„Neu“ ist ein veröffentlichter Beitrag für einen Benutzer, solange er nach dessen Marke „zuletzt
gesehen“ veröffentlicht wurde (``news_seen``). Ohne Marke zählt der Zeitpunkt, zu dem das Konto
angelegt wurde: Was vorher erschien, ist nicht neu. Eigene Beiträge sind für den Verfasser nie neu.

Der Text nutzt die Auszeichnung der Release-Notizen (``changelog.render_text``); es gibt keinen
zweiten Parser.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime

from markupsafe import Markup

from . import audit
from .changelog import render_text
from .config import AppConfig
from .db import Database, from_db_timestamp, inserted_id, to_db_timestamp, utc_now
from .fielderrors import Collector
from .repository import User

GENERAL = "portal"
"""Thema „Portal allgemein“. Keine Anwendung trägt diese Kennung (Test)."""
GENERAL_TITLE = "Portal allgemein"
MAX_TITLE = 120
MAX_BODY = 4000
PANEL_SIZE = 5
"""So viele Beiträge zeigt die Leiste; alle stehen auf der Seite ``/news``."""
PAGE_SIZE = 20

_COLUMNS = "id, topic, title, body, published_at, created_by, updated_at"


@dataclass(frozen=True)
class Topic:
    key: str
    """:data:`GENERAL` oder die Kennung einer Anwendung."""
    title: str


@dataclass(frozen=True)
class Post:
    id: int
    topic: str
    title: str
    body: str
    published_at: datetime | None
    created_by: str
    updated_at: datetime

    @property
    def draft(self) -> bool:
        return self.published_at is None

    @property
    def shown_at(self) -> datetime:
        """Datum am Beitrag: veröffentlicht, beim Entwurf zuletzt geändert."""
        return self.published_at or self.updated_at

    @property
    def html(self) -> Markup:
        return render_text(self.body)


@dataclass(frozen=True)
class Scope:
    """Was ein Benutzer sehen darf."""

    everything: bool
    """Admin: alle Themen, auch Entwürfe und Themen ausgeschalteter Anwendungen."""
    topics: tuple[str, ...]
    """Sonst: diese Themen, nur veröffentlicht."""

    def where(self) -> tuple[str, list[object]]:
        if self.everything:
            return "1 = 1", []
        marks = ", ".join("?" for _ in self.topics)
        return f"published_at IS NOT NULL AND topic IN ({marks})", list(self.topics)


def topics(apps: Iterable[AppConfig]) -> tuple[Topic, ...]:
    """Auswahl im Formular: „Portal allgemein“ und jede eingeschaltete Anwendung mit ihrem Titel."""
    return (Topic(GENERAL, GENERAL_TITLE), *(Topic(app.id, app.title) for app in apps))


def scope_of(user: User, apps: Iterable[AppConfig]) -> Scope:
    """``apps`` sind die eingeschalteten Anwendungen (``Settings.apps``)."""
    allowed = tuple(app.id for app in apps if user.can_use(app.id))
    return Scope(user.is_admin, (GENERAL, *allowed))


def _single_line(value: str) -> str:
    return " ".join("".join(c if c.isprintable() else " " for c in value).split())


def _multi_line(value: str) -> str:
    text = value.replace("\r\n", "\n").replace("\r", "\n")
    kept = "".join(c if c == "\n" or c.isprintable() else " " for c in text)
    lines = [line.rstrip() for line in kept.split("\n")]
    return "\n".join(lines).strip("\n")


def clean_title(value: str) -> str:
    title = _single_line(value)
    if not title:
        raise ValueError("Bitte einen Titel eingeben.")
    if len(title) > MAX_TITLE:
        raise ValueError(f"Der Titel ist zu lang (höchstens {MAX_TITLE} Zeichen).")
    return title


def clean_body(value: str) -> str:
    body = _multi_line(value)
    if not body.strip():
        raise ValueError("Bitte einen Text eingeben.")
    if len(body) > MAX_BODY:
        raise ValueError(f"Der Text ist zu lang (höchstens {MAX_BODY} Zeichen).")
    return body


def clean_post(
    topic: str, title: str, body: str, known: Iterable[Topic], *, keep: str = ""
) -> tuple[str, str, str]:
    """Prüft die Felder des Formulars; Fehler je Feld als ``FormError``. ``keep`` ist das bisherige
    Thema beim Ändern: Es bleibt wählbar, auch wenn seine Anwendung inzwischen ausgeschaltet ist."""
    errors = Collector()
    allowed = {entry.key for entry in known} | ({keep} if keep else set())
    with errors.field("topic"):
        if topic not in allowed:
            raise ValueError("Bitte ein Thema aus der Auswahl wählen.")
    with errors.field("title"):
        title = clean_title(title)
    with errors.field("body"):
        body = clean_body(body)
    errors.raise_if_any()
    return topic, title, body


def _post(row: sqlite3.Row) -> Post:
    published = row["published_at"]
    return Post(
        id=row["id"],
        topic=row["topic"],
        title=row["title"],
        body=row["body"],
        published_at=from_db_timestamp(published) if published else None,
        created_by=row["created_by"],
        updated_at=from_db_timestamp(row["updated_at"]),
    )


def _state(published: bool) -> str:
    return "veröffentlicht" if published else "Entwurf"


class NewsStore:
    def __init__(self, database: Database) -> None:
        self._db = database

    # --- lesen ---------------------------------------------------------------------------------

    def _since(self, conn: sqlite3.Connection, user: User) -> str:
        """Ab wann ein Beitrag für den Benutzer neu ist: zuletzt gesehen, sonst Konto angelegt."""
        row = conn.execute(
            "SELECT COALESCE((SELECT seen_at FROM news_seen WHERE user_id = ?),"
            " (SELECT created_at FROM users WHERE id = ?))",
            (user.id, user.id),
        ).fetchone()
        return row[0] or to_db_timestamp(utc_now())

    def since(self, user: User) -> datetime:
        with self._db.connect() as conn:
            return from_db_timestamp(self._since(conn, user))

    def unread(self, user: User, scope: Scope) -> int:
        """Zahl für die Plakette: sichtbar, veröffentlicht, noch nicht gesehen, nicht selbst
        geschrieben."""
        where, values = scope.where()
        # where kommt aus Scope.where: fester Text und Platzhalter, nie ein Wert.
        query = (
            "SELECT COUNT(*) FROM news_posts"  # noqa: S608
            " WHERE published_at IS NOT NULL AND published_at > ?"
            " AND created_by <> ? COLLATE NOCASE AND " + where
        )
        with self._db.connect() as conn:
            return conn.execute(
                query, (self._since(conn, user), user.username, *values)
            ).fetchone()[0]

    def is_new(self, post: Post, user: User, since: datetime) -> bool:
        return (
            post.published_at is not None
            and post.published_at > since
            and post.created_by.casefold() != user.username.casefold()
        )

    def topic_counts(self, scope: Scope) -> dict[str, int]:
        """Sichtbare Beiträge je Thema, für den Filter."""
        where, values = scope.where()
        query = f"SELECT topic, COUNT(*) FROM news_posts WHERE {where} GROUP BY topic"  # noqa: S608
        with self._db.connect() as conn:
            rows = conn.execute(query, values).fetchall()
        return {row[0]: row[1] for row in rows}

    def posts(self, scope: Scope, *, topic: str = "", limit: int, offset: int = 0) -> list[Post]:
        """Sichtbare Beiträge: Entwürfe (nur für Admins) zuerst, dann die neuesten."""
        where, values = scope.where()
        if topic:
            where += " AND topic = ?"
            values.append(topic)
        query = (
            f"SELECT {_COLUMNS} FROM news_posts WHERE {where}"  # noqa: S608
            " ORDER BY published_at IS NOT NULL, COALESCE(published_at, updated_at) DESC,"
            " id DESC LIMIT ? OFFSET ?"
        )
        with self._db.connect() as conn:
            rows = conn.execute(query, (*values, limit, offset)).fetchall()
        return [_post(row) for row in rows]

    def get(self, post_id: int) -> Post | None:
        """Ein Beitrag ohne Prüfung der Sichtbarkeit: nur für die Seiten der Admins."""
        with self._db.connect() as conn:
            row = conn.execute(
                f"SELECT {_COLUMNS} FROM news_posts WHERE id = ?",  # noqa: S608
                (post_id,),
            ).fetchone()
        return _post(row) if row else None

    # --- schreiben: der Eintrag im Änderungsprotokoll steht in derselben Transaktion -----------

    def create(
        self, topic: str, title: str, body: str, *, publish: bool, actor: str, ip: str
    ) -> int:
        now = to_db_timestamp(utc_now())
        with self._db.transaction() as conn:
            post_id = inserted_id(
                conn.execute(
                    "INSERT INTO news_posts (topic, title, body, published_at, created_at,"
                    " created_by, updated_at, updated_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (topic, title, body, now if publish else None, now, actor, now, actor),
                )
            )
            target = f"#{post_id} {title} ({topic}, {_state(publish)})"
            audit.write(conn, actor, ip, "Neuigkeit anlegen", target=target)
        return post_id

    def update(
        self, post_id: int, topic: str, title: str, body: str, *, publish: bool, actor: str, ip: str
    ) -> bool:
        """Ändert einen Beitrag. Ein schon veröffentlichter behält sein Datum und gilt damit für
        niemanden erneut als neu; ein Entwurf bekommt es beim Veröffentlichen."""
        now = to_db_timestamp(utc_now())
        with self._db.transaction() as conn:
            row = conn.execute(
                "SELECT published_at FROM news_posts WHERE id = ?", (post_id,)
            ).fetchone()
            if row is None:
                return False
            published = (row["published_at"] or now) if publish else None
            conn.execute(
                "UPDATE news_posts SET topic = ?, title = ?, body = ?, published_at = ?,"
                " updated_at = ?, updated_by = ? WHERE id = ?",
                (topic, title, body, published, now, actor, post_id),
            )
            target = f"#{post_id} {title} ({topic}, {_state(publish)})"
            audit.write(conn, actor, ip, "Neuigkeit ändern", target=target)
        return True

    def delete(self, post_id: int, *, actor: str, ip: str) -> bool:
        with self._db.transaction() as conn:
            row = conn.execute(
                "SELECT topic, title, published_at FROM news_posts WHERE id = ?", (post_id,)
            ).fetchone()
            if row is None:
                return False
            conn.execute("DELETE FROM news_posts WHERE id = ?", (post_id,))
            state = _state(row["published_at"] is not None)
            target = f"#{post_id} {row['title']} ({row['topic']}, {state})"
            audit.write(conn, actor, ip, "Neuigkeit löschen", target=target)
        return True

    def mark_seen(self, user: User) -> None:
        """Merkt „zuletzt gesehen“ für diesen Benutzer: Ab jetzt ist nichts mehr neu."""
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT INTO news_seen (user_id, seen_at) VALUES (?, ?)"
                " ON CONFLICT (user_id) DO UPDATE SET seen_at = excluded.seen_at",
                (user.id, to_db_timestamp(utc_now())),
            )
