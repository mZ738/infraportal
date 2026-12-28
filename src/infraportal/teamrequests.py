"""Sachgebiet anfragen (Migration 133): Wer keinem Sachgebiet angehört, fragt eines an.

Je Person gibt es höchstens eine offene Anfrage (eindeutiger Teilindex in der Datenbank). Über
eine Anfrage entscheidet jedes nicht gesperrte Mitglied des angefragten Sachgebiets und jeder
Admin, nie die Person selbst. Geprüft wird das hier, in derselben Schreibtransaktion, die die
Anfrage schließt: Von zwei gleichzeitigen Entscheidungen gewinnt genau eine, die zweite findet
keine offene Anfrage mehr.

Dieses Modul hält nur die Anfragen. Was eine Genehmigung bewirkt (Zuordnung,
Standard-Berechtigungen des Sachgebiets), steht in ``web/team_requests.py``.

Zustände: ``open`` → ``approved`` | ``rejected`` | ``withdrawn`` (von der Person selbst) |
``expired`` (das Sachgebiet gibt es nicht mehr).
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime

from .db import Database, from_db_timestamp, inserted_id, to_db_timestamp, utc_now
from .repository import ROLE_ADMIN
from .team_term import TERM

OPEN = "open"
APPROVED = "approved"
REJECTED = "rejected"
WITHDRAWN = "withdrawn"
EXPIRED = "expired"
STATUS_TITLES = {
    OPEN: "wartet auf Genehmigung",
    APPROVED: "genehmigt",
    REJECTED: "abgelehnt",
    WITHDRAWN: "zurückgezogen",
    EXPIRED: "verfallen",
}
MAX_REASON = 200
"""Länge des Grunds einer Ablehnung; passt mit Namen in einen Eintrag des Protokolls."""

_COLUMNS = (
    "r.id, r.user_id, u.username, u.display_name, r.team, r.status, r.created_at,"
    " r.decided_at, r.decided_by, r.reason"
)
_FROM = " FROM team_requests r JOIN users u ON u.id = r.user_id"


class OpenRequestError(ValueError):
    """Die Person hat schon eine offene Anfrage."""


@dataclass(frozen=True)
class TeamRequest:
    id: int
    user_id: int
    username: str
    display_name: str
    team: str
    status: str
    created_at: datetime
    decided_at: datetime | None = None
    decided_by: str = ""
    reason: str = ""

    @property
    def label(self) -> str:
        """Zur Anzeige: der Name, sonst der Benutzername."""
        return self.display_name or self.username

    @property
    def status_title(self) -> str:
        return STATUS_TITLES[self.status]


def _key(team: str) -> str:
    return " ".join(team.split()).casefold()


def _request(row: sqlite3.Row) -> TeamRequest:
    return TeamRequest(
        row["id"],
        row["user_id"],
        row["username"],
        row["display_name"],
        row["team"],
        row["status"],
        from_db_timestamp(row["created_at"]),
        from_db_timestamp(row["decided_at"]) if row["decided_at"] else None,
        row["decided_by"],
        row["reason"],
    )


def _may_decide(conn: sqlite3.Connection, decider_id: int, request: sqlite3.Row) -> bool:
    """Darf dieses Konto jetzt über diese Anfrage entscheiden? Nie über die eigene, nie
    gesperrt; sonst Admins immer und Mitglieder des Sachgebiets, ob eingeschränkt oder nicht."""
    if decider_id == request["user_id"]:
        return False
    decider = conn.execute(
        "SELECT role FROM users WHERE id = ? AND disabled_at IS NULL", (decider_id,)
    ).fetchone()
    if decider is None:
        return False
    if decider["role"] == ROLE_ADMIN:
        return True
    teams = conn.execute("SELECT team FROM user_teams WHERE user_id = ?", (decider_id,))
    return _key(request["team"]) in {_key(row["team"]) for row in teams}


class TeamRequests:
    def __init__(self, database: Database) -> None:
        self._db = database

    def get(self, request_id: int) -> TeamRequest | None:
        with self._db.connect() as conn:
            row = conn.execute(
                f"SELECT {_COLUMNS}{_FROM} WHERE r.id = ?",
                (request_id,),
            ).fetchone()
        return _request(row) if row else None

    def open_for(self, user_id: int) -> TeamRequest | None:
        """Die offene Anfrage der Person, sonst None."""
        with self._db.connect() as conn:
            row = conn.execute(
                f"SELECT {_COLUMNS}{_FROM} WHERE r.user_id = ? AND r.status = ?",
                (user_id, OPEN),
            ).fetchone()
        return _request(row) if row else None

    def latest_for(self, user_id: int) -> TeamRequest | None:
        """Die jüngste Anfrage der Person, gleich in welchem Zustand: der Stand fürs Konto."""
        with self._db.connect() as conn:
            row = conn.execute(
                f"SELECT {_COLUMNS}{_FROM} WHERE r.user_id = ? ORDER BY r.id DESC LIMIT 1",
                (user_id,),
            ).fetchone()
        return _request(row) if row else None

    def create(self, user_id: int, team: str) -> TeamRequest:
        """Legt die Anfrage an. :class:`OpenRequestError`, wenn die Person schon eine offene
        hat; das entscheidet der Teilindex, auch bei zwei gleichzeitigen Formularen."""
        name = " ".join(team.split())
        if not name:
            raise ValueError(f"{TERM.one} fehlt")
        try:
            with self._db.transaction() as conn:
                cursor = conn.execute(
                    "INSERT INTO team_requests (user_id, team, status, created_at)"
                    " VALUES (?, ?, ?, ?)",
                    (user_id, name, OPEN, to_db_timestamp(utc_now())),
                )
                number = inserted_id(cursor)
        except sqlite3.IntegrityError as exc:
            raise OpenRequestError("Es gibt schon eine offene Anfrage") from exc
        found = self.get(number)
        if found is None:  # das Konto wurde im selben Augenblick gelöscht
            raise ValueError("Die Anfrage ließ sich nicht anlegen")
        return found

    def withdraw(self, user_id: int) -> TeamRequest | None:
        """Die Person zieht ihre offene Anfrage zurück; None, wenn es keine gab."""
        now = to_db_timestamp(utc_now())
        with self._db.transaction() as conn:
            row = conn.execute(
                "SELECT id FROM team_requests WHERE user_id = ? AND status = ?", (user_id, OPEN)
            ).fetchone()
            if row is None:
                return None
            conn.execute(
                "UPDATE team_requests SET status = ?, decided_at = ?, seen_at = ? WHERE id = ?",
                (WITHDRAWN, now, now, row["id"]),
            )
        return self.get(row["id"])

    def any_open(self) -> bool:
        with self._db.connect() as conn:
            found = conn.execute(
                "SELECT 1 FROM team_requests WHERE status = ? LIMIT 1", (OPEN,)
            ).fetchone()
        return found is not None

    def expire_unknown(self, known: Iterable[str]) -> list[TeamRequest]:
        """Offene Anfragen für Sachgebiete, die es nicht mehr gibt, verfallen. Liefert sie."""
        keys = {_key(name) for name in known}
        with self._db.connect() as conn:
            rows = conn.execute("SELECT team FROM team_requests WHERE status = ?", (OPEN,))
            if all(_key(row["team"]) in keys for row in rows):
                return []  # der gewöhnliche Fall: ohne Schreibtransaktion
        now = to_db_timestamp(utc_now())
        with self._db.transaction() as conn:
            rows = conn.execute(
                "SELECT id, team FROM team_requests WHERE status = ?", (OPEN,)
            ).fetchall()
            gone = [row["id"] for row in rows if _key(row["team"]) not in keys]
            conn.executemany(
                "UPDATE team_requests SET status = ?, decided_at = ? WHERE id = ? AND status = ?",
                [(EXPIRED, now, number, OPEN) for number in gone],
            )
        return [found for number in gone if (found := self.get(number)) is not None]

    def decidable(self, decider_id: int) -> list[TeamRequest]:
        """Offene Anfragen, über die dieses Konto jetzt entscheiden darf; die ältesten zuerst."""
        with self._db.connect() as conn:
            rows = conn.execute(
                f"SELECT {_COLUMNS}{_FROM} WHERE r.status = ? ORDER BY r.id",
                (OPEN,),
            ).fetchall()
            return [_request(row) for row in rows if _may_decide(conn, decider_id, row)]

    def count_for(self, decider_id: int) -> int:
        """Zähler der Portalleiste. Ohne offene Anfragen genügt eine Abfrage."""
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT user_id, team FROM team_requests WHERE status = ?", (OPEN,)
            ).fetchall()
            return sum(1 for row in rows if _may_decide(conn, decider_id, row))

    def decide(
        self, request_id: int, decider_id: int, status: str, *, reason: str = ""
    ) -> TeamRequest | None:
        """Schließt eine offene Anfrage mit ``approved`` oder ``rejected``.

        None, wenn es die Anfrage nicht (mehr) offen gibt oder dieses Konto nicht über sie
        entscheiden darf. Prüfung und Schließen stehen in einer Schreibtransaktion: Eine zweite
        Entscheidung über dieselbe Anfrage bekommt None und bewirkt nichts.
        """
        if status not in (APPROVED, REJECTED):
            raise ValueError(f"Unbekannte Entscheidung {status!r}")
        with self._db.transaction() as conn:
            row = conn.execute(
                "SELECT id, user_id, team FROM team_requests WHERE id = ? AND status = ?",
                (request_id, OPEN),
            ).fetchone()
            if row is None or not _may_decide(conn, decider_id, row):
                return None
            decider = conn.execute(
                "SELECT username FROM users WHERE id = ?", (decider_id,)
            ).fetchone()
            conn.execute(
                "UPDATE team_requests SET status = ?, decided_at = ?, decided_by = ?, reason = ?"
                " WHERE id = ? AND status = ?",
                (
                    status,
                    to_db_timestamp(utc_now()),
                    decider["username"],
                    " ".join(reason.split())[:MAX_REASON] if status == REJECTED else "",
                    request_id,
                    OPEN,
                ),
            )
        return self.get(request_id)

    def take_notices(self, user_id: int) -> list[TeamRequest]:
        """Entscheidungen, die die Person noch nicht gesehen hat, und merkt sie als gesehen:
        Jede kommt genau einmal zurück."""
        with self._db.connect() as conn:
            pending = conn.execute(
                "SELECT 1 FROM team_requests WHERE user_id = ? AND seen_at IS NULL"
                " AND status != ? LIMIT 1",
                (user_id, OPEN),
            ).fetchone()
        if pending is None:
            return []  # der gewöhnliche Fall: ohne Schreibtransaktion
        with self._db.transaction() as conn:
            rows = conn.execute(
                f"SELECT {_COLUMNS}{_FROM} WHERE r.user_id = ? AND r.seen_at IS NULL"
                " AND r.status != ? ORDER BY r.id",
                (user_id, OPEN),
            ).fetchall()
            conn.execute(
                "UPDATE team_requests SET seen_at = ? WHERE user_id = ? AND seen_at IS NULL"
                " AND status != ?",
                (to_db_timestamp(utc_now()), user_id, OPEN),
            )
        return [_request(row) for row in rows]
