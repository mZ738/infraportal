"""Git: was nicht im Repository steht (Sachgebiet, Name, wer gepusht hat, Beobachter, Token)."""

from __future__ import annotations

import re
import secrets
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from ..db import Database, from_db_timestamp, inserted_id, to_db_timestamp
from ..security import hash_token

MAX_DESCRIPTION = 300
MAX_TOKEN_NAME = 60
MAX_TOKENS_PER_USER = 20
TOKEN_PREFIX = "pgt_"  # noqa: S105 - Vorsatz zur Wiedererkennung, kein Geheimnis
TOKEN_DAYS = (30, 90, 365)
"""Laufzeiten zur Auswahl; dazu „läuft nicht ab“ (``NO_EXPIRY``)."""
NO_EXPIRY = 0
VIA_PORTAL = "portal"
VIA_GIT = "git"
MAX_MR_TITLE = 200
MAX_MR_TEXT = 20000
MR_OPEN, MR_MERGED, MR_CLOSED = "open", "merged", "closed"
_TOUCH_EVERY = timedelta(minutes=5)
_NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,62}")


class NameTakenError(ValueError):
    """Den Namen gibt es schon (auch in einem Sachgebiet, das der Benutzer nicht sieht)."""


def check_name(raw: str) -> str:
    """Name eines Repositorys für die Adresse: Kleinbuchstaben, Ziffern, Punkt, Minus,
    Unterstrich; ValueError sonst."""
    name = raw.strip().lower()
    if _NAME.fullmatch(name) is None or name.endswith((".git", ".")) or ".." in name:
        raise ValueError(
            "Der Name besteht aus Kleinbuchstaben, Ziffern, Punkt, Minus und Unterstrich,"
            " beginnt mit Buchstabe oder Ziffer, hat höchstens 63 Zeichen und endet nicht"
            " auf .git."
        )
    return name


@dataclass(frozen=True)
class RepoRow:
    id: int
    team: str
    name: str
    description: str
    head: str
    changed_at: datetime | None
    created_by: str
    created_at: datetime
    archived_at: datetime | None

    @property
    def archived(self) -> bool:
        return self.archived_at is not None


@dataclass(frozen=True)
class Push:
    at: datetime
    username: str
    via: str
    ref: str
    old: str
    new: str
    forced: bool

    @property
    def branch(self) -> str:
        return self.ref.removeprefix("refs/heads/")


@dataclass(frozen=True)
class Token:
    id: int
    user_id: int
    name: str
    hint: str
    can_write: bool
    created_at: datetime
    expires_at: datetime | None
    """None: läuft nicht ab."""
    last_used_at: datetime | None
    revoked_at: datetime | None

    def usable(self, now: datetime) -> bool:
        return self.revoked_at is None and not self.expired(now)

    def expired(self, now: datetime) -> bool:
        return self.expires_at is not None and self.expires_at <= now


@dataclass(frozen=True)
class MergeRequest:
    """Antrag, einen Branch nach main zu übernehmen (seit 3.56.0)."""

    id: int
    repo_id: int
    number: int
    source: str
    title: str
    description: str
    author: str
    state: str
    created_at: datetime
    updated_at: datetime
    closed_by: str
    closed_at: datetime | None
    source_head: str
    merge_commit: str


@dataclass(frozen=True)
class MrComment:
    username: str
    body: str
    at: datetime


def _time(value: str | None) -> datetime | None:
    return from_db_timestamp(value) if value else None


def _repo(row: sqlite3.Row) -> RepoRow:
    return RepoRow(
        id=row["id"],
        team=row["team"],
        name=row["name"],
        description=row["description"],
        head=row["head"],
        changed_at=_time(row["changed_at"]),
        created_by=row["created_by"],
        created_at=from_db_timestamp(row["created_at"]),
        archived_at=_time(row["archived_at"]),
    )


def _token(row: sqlite3.Row) -> Token:
    return Token(
        id=row["id"],
        user_id=row["user_id"],
        name=row["name"],
        hint=row["hint"],
        can_write=bool(row["can_write"]),
        created_at=from_db_timestamp(row["created_at"]),
        expires_at=_time(row["expires_at"]),
        last_used_at=_time(row["last_used_at"]),
        revoked_at=_time(row["revoked_at"]),
    )


def _mr(row: sqlite3.Row) -> MergeRequest:
    return MergeRequest(
        id=row["id"],
        repo_id=row["repo_id"],
        number=row["number"],
        source=row["source"],
        title=row["title"],
        description=row["description"],
        author=row["author"],
        state=row["state"],
        created_at=from_db_timestamp(row["created_at"]),
        updated_at=from_db_timestamp(row["updated_at"]),
        closed_by=row["closed_by"],
        closed_at=_time(row["closed_at"]),
        source_head=row["source_head"],
        merge_commit=row["merge_commit"],
    )


class GitRepository:
    def __init__(self, database: Database) -> None:
        self._db = database

    # --- Repositories --------------------------------------------------------------------

    def all(self, *, archived: bool = False) -> list[RepoRow]:
        """Die Repositories, die die laufende Anfrage sieht (teamscope), nach Sachgebiet."""
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM git_repos WHERE (archived_at IS NOT NULL) = ?"
                " ORDER BY team COLLATE NOCASE, name COLLATE NOCASE",
                (int(archived),),
            ).fetchall()
        return [_repo(row) for row in rows]

    def by_name(self, name: str) -> RepoRow | None:
        with self._db.connect() as conn:
            row = conn.execute("SELECT * FROM git_repos WHERE name = ?", (name,)).fetchone()
        return _repo(row) if row is not None else None

    def create(self, team: str, name: str, description: str, by: str, now: datetime) -> int:
        try:
            with self._db.transaction() as conn:
                return inserted_id(
                    conn.execute(
                        "INSERT INTO git_repos (team, name, description, created_by, created_at)"
                        " VALUES (?, ?, ?, ?, ?)",
                        (team, name, description[:MAX_DESCRIPTION], by, to_db_timestamp(now)),
                    )
                )
        except sqlite3.IntegrityError:
            raise NameTakenError("Diesen Namen gibt es schon.") from None

    def remove(self, repo_id: int) -> None:
        """Entfernt den Eintrag samt Verlauf der Pushes und Beobachtern. Für ein Repository,
        dessen Ordner nicht angelegt werden konnte, und beim endgültigen Löschen."""
        with self._db.transaction() as conn:
            conn.execute("DELETE FROM git_repos WHERE id = ?", (repo_id,))

    def set_description(self, repo_id: int, description: str) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE git_repos SET description = ? WHERE id = ?",
                (description[:MAX_DESCRIPTION], repo_id),
            )

    def set_archived(self, repo_id: int, archived: bool, now: datetime) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE git_repos SET archived_at = ? WHERE id = ?",
                (to_db_timestamp(now) if archived else None, repo_id),
            )

    # --- Stände --------------------------------------------------------------------------

    def record_push(
        self,
        repo_id: int,
        username: str,
        via: str,
        ref: str,
        old: str,
        new: str,
        forced: bool,
        now: datetime,
        *,
        head: str | None = None,
    ) -> None:
        """Hält einen gesetzten Branch fest. ``head``: die neue Spitze von main (leer, wenn
        main gelöscht wurde); None lässt sie, wie sie ist."""
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT INTO git_pushes (repo_id, at, username, via, ref, old, new, forced)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (repo_id, to_db_timestamp(now), username, via, ref, old, new, int(forced)),
            )
            if head is not None:
                conn.execute(
                    "UPDATE git_repos SET head = ?, changed_at = ? WHERE id = ?",
                    (head, to_db_timestamp(now), repo_id),
                )

    def pushes(self, repo_id: int, limit: int = 50) -> list[Push]:
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM git_pushes WHERE repo_id = ? ORDER BY id DESC LIMIT ?",
                (repo_id, limit),
            ).fetchall()
        return [
            Push(
                from_db_timestamp(row["at"]),
                row["username"],
                row["via"],
                row["ref"],
                row["old"],
                row["new"],
                bool(row["forced"]),
            )
            for row in rows
        ]

    # --- Beobachten ----------------------------------------------------------------------

    def watch(self, repo_id: int, user_id: int, on: bool, now: datetime) -> None:
        with self._db.transaction() as conn:
            if on:
                conn.execute(
                    "INSERT OR IGNORE INTO git_watchers (repo_id, user_id, created_at)"
                    " VALUES (?, ?, ?)",
                    (repo_id, user_id, to_db_timestamp(now)),
                )
            else:
                conn.execute(
                    "DELETE FROM git_watchers WHERE repo_id = ? AND user_id = ?",
                    (repo_id, user_id),
                )

    def watching(self, repo_id: int, user_id: int) -> bool:
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM git_watchers WHERE repo_id = ? AND user_id = ?",
                (repo_id, user_id),
            ).fetchone()
        return row is not None

    def watcher_ids(self, repo_id: int) -> list[int]:
        """Beobachter, deren Konto nicht gesperrt ist."""
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT w.user_id FROM git_watchers w JOIN users u ON u.id = w.user_id"
                " WHERE w.repo_id = ? AND u.disabled_at IS NULL ORDER BY w.user_id",
                (repo_id,),
            ).fetchall()
        return [row["user_id"] for row in rows]

    def watched_ids(self, user_id: int) -> set[int]:
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT repo_id FROM git_watchers WHERE user_id = ?", (user_id,)
            ).fetchall()
        return {row["repo_id"] for row in rows}

    # --- Token ---------------------------------------------------------------------------

    def tokens(self, user_id: int) -> list[Token]:
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM git_tokens WHERE user_id = ? ORDER BY revoked_at IS NOT NULL,"
                " id DESC",
                (user_id,),
            ).fetchall()
        return [_token(row) for row in rows]

    def create_token(
        self, user_id: int, name: str, can_write: bool, days: int, now: datetime
    ) -> tuple[int, str]:
        """Legt ein Token an und liefert (Nummer, Token im Klartext). Der Klartext ist danach
        nirgends mehr zu lesen. ``days`` = ``NO_EXPIRY``: läuft nicht ab. ValueError bei zu
        vielen gültigen Token."""
        plain = TOKEN_PREFIX + secrets.token_urlsafe(30)
        with self._db.transaction() as conn:
            active = conn.execute(
                "SELECT COUNT(*) FROM git_tokens WHERE user_id = ? AND revoked_at IS NULL"
                " AND (expires_at IS NULL OR expires_at > ?)",
                (user_id, to_db_timestamp(now)),
            ).fetchone()[0]
            if active >= MAX_TOKENS_PER_USER:
                raise ValueError(f"Höchstens {MAX_TOKENS_PER_USER} gültige Token je Benutzer.")
            token_id = inserted_id(
                conn.execute(
                    "INSERT INTO git_tokens (user_id, name, token_hash, hint, can_write,"
                    " created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        user_id,
                        name[:MAX_TOKEN_NAME],
                        hash_token(plain),
                        plain[-4:],
                        int(can_write),
                        to_db_timestamp(now),
                        to_db_timestamp(now + timedelta(days=days)) if days else None,
                    ),
                )
            )
        return token_id, plain

    def revoke_token(self, user_id: int, token_id: int, now: datetime) -> bool:
        with self._db.transaction() as conn:
            cursor = conn.execute(
                "UPDATE git_tokens SET revoked_at = ? WHERE id = ? AND user_id = ?"
                " AND revoked_at IS NULL",
                (to_db_timestamp(now), token_id, user_id),
            )
            return cursor.rowcount > 0

    def find_token(self, plain: str, now: datetime) -> Token | None:
        """Das gültige Token zu diesem Klartext; vermerkt die Nutzung (höchstens alle 5 min)."""
        if not plain.startswith(TOKEN_PREFIX) or len(plain) > 128:
            return None
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM git_tokens WHERE token_hash = ?", (hash_token(plain),)
            ).fetchone()
        if row is None:
            return None
        token = _token(row)
        if not token.usable(now):
            return None
        if token.last_used_at is None or now - token.last_used_at >= _TOUCH_EVERY:
            with self._db.transaction() as conn:
                conn.execute(
                    "UPDATE git_tokens SET last_used_at = ? WHERE id = ?",
                    (to_db_timestamp(now), token.id),
                )
        return token

    # --- Merge Requests (seit 3.56.0) ----------------------------------------------------

    def create_mr(
        self, repo_id: int, source: str, title: str, description: str, by: str, now: datetime
    ) -> int:
        """Legt einen Merge Request an; liefert seine Nummer im Repository."""
        stamp = to_db_timestamp(now)
        with self._db.transaction() as conn:
            row = conn.execute(
                "SELECT COALESCE(MAX(number), 0) + 1 FROM git_merge_requests WHERE repo_id = ?",
                (repo_id,),
            ).fetchone()
            number = int(row[0])
            conn.execute(
                "INSERT INTO git_merge_requests (repo_id, number, source, title, description,"
                " author, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    repo_id,
                    number,
                    source,
                    title[:MAX_MR_TITLE],
                    description[:MAX_MR_TEXT],
                    by,
                    stamp,
                    stamp,
                ),
            )
        return number

    def mrs(self, repo_id: int, state: str | None = MR_OPEN) -> list[MergeRequest]:
        """Merge Requests eines Repositorys, neueste zuerst; ``state`` None: alle."""
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM git_merge_requests WHERE repo_id = ?"
                " AND (? IS NULL OR state = ?) ORDER BY number DESC",
                (repo_id, state, state),
            ).fetchall()
        return [_mr(row) for row in rows]

    def mr_counts(self, repo_id: int) -> dict[str, int]:
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT state, COUNT(*) AS n FROM git_merge_requests WHERE repo_id = ?"
                " GROUP BY state",
                (repo_id,),
            ).fetchall()
        found = {MR_OPEN: 0, MR_MERGED: 0, MR_CLOSED: 0}
        found.update({row["state"]: row["n"] for row in rows})
        return found

    def mr(self, repo_id: int, number: int) -> MergeRequest | None:
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM git_merge_requests WHERE repo_id = ? AND number = ?",
                (repo_id, number),
            ).fetchone()
        return _mr(row) if row is not None else None

    def open_mr_for(self, repo_id: int, source: str) -> MergeRequest | None:
        """Der offene Merge Request dieses Branches, falls es einen gibt."""
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM git_merge_requests WHERE repo_id = ? AND source = ?"
                " AND state = ? ORDER BY number DESC LIMIT 1",
                (repo_id, source, MR_OPEN),
            ).fetchone()
        return _mr(row) if row is not None else None

    def finish_mr(
        self,
        mr_id: int,
        state: str,
        by: str,
        now: datetime,
        *,
        source_head: str = "",
        merge_commit: str = "",
    ) -> bool:
        """Mergt, schließt oder öffnet (``state`` open) einen Merge Request. False, wenn er
        inzwischen nicht mehr im erwarteten Zustand war."""
        stamp = to_db_timestamp(now)
        with self._db.transaction() as conn:
            if state == MR_OPEN:
                done = conn.execute(
                    "UPDATE git_merge_requests SET state = ?, updated_at = ?, closed_by = '',"
                    " closed_at = NULL, source_head = '' WHERE id = ? AND state = ?",
                    (MR_OPEN, stamp, mr_id, MR_CLOSED),
                )
            else:
                done = conn.execute(
                    "UPDATE git_merge_requests SET state = ?, updated_at = ?, closed_by = ?,"
                    " closed_at = ?, source_head = ?, merge_commit = ?"
                    " WHERE id = ? AND state = ?",
                    (state, stamp, by, stamp, source_head, merge_commit, mr_id, MR_OPEN),
                )
        return done.rowcount == 1

    def add_mr_comment(self, mr_id: int, username: str, body: str, now: datetime) -> None:
        stamp = to_db_timestamp(now)
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT INTO git_mr_comments (mr_id, username, body, at) VALUES (?, ?, ?, ?)",
                (mr_id, username, body[:MAX_MR_TEXT], stamp),
            )
            conn.execute(
                "UPDATE git_merge_requests SET updated_at = ? WHERE id = ?", (stamp, mr_id)
            )

    def mr_comments(self, mr_id: int) -> list[MrComment]:
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM git_mr_comments WHERE mr_id = ? ORDER BY id", (mr_id,)
            ).fetchall()
        return [
            MrComment(row["username"], row["body"], from_db_timestamp(row["at"])) for row in rows
        ]

    # --- Verweise in Kommentaren von Ständen (seit 3.57.0) -------------------------------

    def index_commits(
        self, repo_id: int, found: Sequence[tuple[str, str, datetime, str, int]]
    ) -> None:
        """Hält (Stand, erste Zeile, Zeit, Präfix, Nummer) fest; Bekanntes bleibt, wie es ist."""
        if not found:
            return
        with self._db.transaction() as conn:
            conn.executemany(
                "INSERT OR IGNORE INTO git_commit_refs"
                " (repo_id, sha, summary, at, ref_prefix, ref_id) VALUES (?, ?, ?, ?, ?, ?)",
                [
                    (repo_id, sha, summary[:200], to_db_timestamp(at), prefix, number)
                    for sha, summary, at, prefix, number in found
                ],
            )

    def unindexed_ids(self) -> list[int]:
        """Repositories, deren Verlauf noch nie ganz nach Verweisen durchsucht wurde."""
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT id FROM git_repos WHERE id NOT IN (SELECT repo_id FROM git_commit_indexed)"
                " ORDER BY id"
            ).fetchall()
        return [int(row[0]) for row in rows]

    def mark_indexed(self, repo_id: int) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO git_commit_indexed (repo_id) VALUES (?)", (repo_id,)
            )
