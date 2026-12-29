"""Was der AD-Gruppen-Wächter speichert: die Mitglieder der beobachteten Gruppen und was sich
daran geändert hat.

Das sind Personendaten (Konto und Name). Gespeichert wird nur für Gruppen, die in der Verwaltung
eingetragen sind; nimmt man eine Gruppe aus der Liste, löscht die nächste Prüfung ihre
Mitglieder und Änderungen.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

from ..clearmark import ClearMark
from ..db import Database, from_db_timestamp, to_db_timestamp
from ..integrations.ldap.directory import AdUser

ADDED = "added"
REMOVED = "removed"
KIND_TITLES = {ADDED: "hinzugekommen", REMOVED: "entfernt"}


@dataclass(frozen=True)
class WatchedGroup:
    id: int
    domain: str
    name: str
    checked_at: datetime | None
    ok: bool
    error: str
    baseline_at: datetime | None
    """Erste gelungene Prüfung; davor gibt es keinen Vergleich und keine Änderungen."""
    members: int
    team: str = ""
    """Sachgebiet (seit 3.45.0), gesetzt auf der Seite der Gruppe; leer = „Sachgebiet fehlt“."""

    @property
    def label(self) -> str:
        return f"{self.name}@{self.domain}"


@dataclass(frozen=True)
class Change:
    id: int
    group_id: int
    group: str
    domain: str
    at: datetime
    kind: str
    sam: str
    display_name: str
    via: str

    @property
    def title(self) -> str:
        return KIND_TITLES[self.kind]


def _moment(value: str | None) -> datetime | None:
    return from_db_timestamp(value) if value else None


class WatchRepository:
    def __init__(self, database: Database) -> None:
        self._db = database

    def set_groups(self, wanted: tuple[tuple[str, str], ...]) -> None:
        """Gleicht die gespeicherten Gruppen mit der Liste der Verwaltung ab. Was nicht mehr in
        der Liste steht, verschwindet samt Mitgliedern und Änderungen."""
        keys = {(domain, name.casefold()) for domain, name in wanted}
        with self._db.transaction() as conn:
            known = {
                (row["domain"], row["name"].casefold()): row["id"]
                for row in conn.execute("SELECT id, domain, name FROM adwatch_groups")
            }
            for key, group_id in known.items():
                if key not in keys:
                    conn.execute("DELETE FROM adwatch_groups WHERE id = ?", (group_id,))
            for domain, name in wanted:
                if (domain, name.casefold()) not in known:
                    conn.execute(
                        "INSERT INTO adwatch_groups (domain, name, ok, error) VALUES (?, ?, 1, '')",
                        (domain, name),
                    )

    def groups(self) -> list[WatchedGroup]:
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT g.id, g.domain, g.name, g.checked_at, g.ok, g.error, g.baseline_at, g.team,"
                " (SELECT COUNT(*) FROM adwatch_members m WHERE m.group_id = g.id) AS members"
                " FROM adwatch_groups g ORDER BY g.domain, g.name COLLATE NOCASE"
            ).fetchall()
        return [
            WatchedGroup(
                id=row["id"],
                domain=row["domain"],
                name=row["name"],
                checked_at=_moment(row["checked_at"]),
                ok=bool(row["ok"]),
                error=row["error"],
                baseline_at=_moment(row["baseline_at"]),
                members=row["members"],
                team=row["team"],
            )
            for row in rows
        ]

    def set_team(self, group_id: int, team: str) -> None:
        with self._db.transaction() as conn:
            conn.execute("UPDATE adwatch_groups SET team = ? WHERE id = ?", (team, group_id))

    def group(self, group_id: int) -> WatchedGroup | None:
        return next((group for group in self.groups() if group.id == group_id), None)

    def members(self, group_id: int) -> list[AdUser]:
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT m.sam, m.display_name, m.via, a.disabled, a.last_logon"
                " FROM adwatch_members m LEFT JOIN adwatch_accounts a"
                " ON a.group_id = m.group_id AND a.sam = m.sam COLLATE NOCASE"
                " WHERE m.group_id = ? ORDER BY m.sam COLLATE NOCASE",
                (group_id,),
            ).fetchall()
        return [
            AdUser(
                row["sam"],
                row["display_name"],
                row["via"],
                None if row["disabled"] is None else bool(row["disabled"]),
                date.fromisoformat(row["last_logon"]) if row["last_logon"] else None,
            )
            for row in rows
        ]

    def apply(
        self, group_id: int, name: str, members: list[AdUser], now: datetime
    ) -> tuple[int, int]:
        """Der gelesene Stand ersetzt den gespeicherten. Liefert (hinzugekommen, entfernt); die
        erste gelungene Prüfung ist der Ausgangsstand und hält keine Änderung fest. ``name``
        ist die Schreibweise, die das AD nennt."""
        stamp = to_db_timestamp(now)
        fresh = {user.sam.casefold(): user for user in members}
        with self._db.transaction() as conn:
            row = conn.execute(
                "SELECT baseline_at FROM adwatch_groups WHERE id = ?", (group_id,)
            ).fetchone()
            if row is None:
                return 0, 0
            first = row["baseline_at"] is None
            old = {
                r["sam"].casefold(): AdUser(r["sam"], r["display_name"], r["via"])
                for r in conn.execute(
                    "SELECT sam, display_name, via FROM adwatch_members WHERE group_id = ?",
                    (group_id,),
                )
            }
            added = [fresh[key] for key in fresh if key not in old]
            removed = [old[key] for key in old if key not in fresh]
            if not first:
                conn.executemany(
                    "INSERT INTO adwatch_changes (group_id, at, kind, sam, display_name, via)"
                    " VALUES (?, ?, ?, ?, ?, ?)",
                    [(group_id, stamp, ADDED, u.sam, u.display_name, u.via) for u in added]
                    + [(group_id, stamp, REMOVED, u.sam, u.display_name, u.via) for u in removed],
                )
            conn.execute("DELETE FROM adwatch_members WHERE group_id = ?", (group_id,))
            conn.executemany(
                "INSERT INTO adwatch_members (group_id, sam, display_name, via)"
                " VALUES (?, ?, ?, ?)",
                [(group_id, u.sam, u.display_name, u.via) for u in fresh.values()],
            )
            # Der Stand der Konten ist keine Änderung der Gruppe: nur der letzte, ohne Verlauf.
            conn.execute("DELETE FROM adwatch_accounts WHERE group_id = ?", (group_id,))
            conn.executemany(
                "INSERT OR REPLACE INTO adwatch_accounts (group_id, sam, disabled, last_logon)"
                " VALUES (?, ?, ?, ?)",
                [
                    (
                        group_id,
                        u.sam,
                        None if u.disabled is None else int(u.disabled),
                        u.last_logon.isoformat() if u.last_logon else None,
                    )
                    for u in fresh.values()
                ],
            )
            conn.execute(
                "UPDATE adwatch_groups SET name = ?, checked_at = ?, ok = 1, error = '',"
                " baseline_at = COALESCE(baseline_at, ?) WHERE id = ?",
                (name, stamp, stamp, group_id),
            )
        return (0, 0) if first else (len(added), len(removed))

    def mark_error(self, group_id: int, error: str, now: datetime) -> None:
        """Die Prüfung ist gescheitert: Der gespeicherte Stand bleibt, niemand gilt als entfernt."""
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE adwatch_groups SET checked_at = ?, ok = 0, error = ? WHERE id = ?",
                (to_db_timestamp(now), error[:300], group_id),
            )

    def changes(
        self, since: datetime, group_id: int | None = None, limit: int = 2000
    ) -> list[Change]:
        query = (
            "SELECT c.id, c.group_id, g.name AS group_name, g.domain, c.at, c.kind, c.sam,"
            " c.display_name, c.via FROM adwatch_changes c"
            " JOIN adwatch_groups g ON g.id = c.group_id WHERE c.at >= ?"
        )
        params: list[object] = [to_db_timestamp(since)]
        if group_id is not None:
            query += " AND c.group_id = ?"
            params.append(group_id)
        with self._db.connect() as conn:
            rows = conn.execute(
                query + " ORDER BY c.at DESC, c.id DESC LIMIT ?", (*params, limit)
            ).fetchall()
        return [
            Change(
                id=row["id"],
                group_id=row["group_id"],
                group=row["group_name"],
                domain=row["domain"],
                at=from_db_timestamp(row["at"]),
                kind=row["kind"],
                sam=row["sam"],
                display_name=row["display_name"],
                via=row["via"],
            )
            for row in rows
        ]

    def change_counts(self, since: datetime) -> dict[int, tuple[int, int]]:
        """Je Gruppe (hinzugekommen, entfernt) seit ``since``; ohne Namen."""
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT group_id, SUM(kind = 'added') AS added, SUM(kind = 'removed') AS removed"
                " FROM adwatch_changes WHERE at >= ? GROUP BY group_id",
                (to_db_timestamp(since),),
            ).fetchall()
        return {row["group_id"]: (row["added"] or 0, row["removed"] or 0) for row in rows}

    # -- Als geklärt markiert (seit 3.63.0) --

    def open_changes(self, since: datetime) -> dict[int, tuple[int, datetime]]:
        """Je Gruppe (Zahl, jüngste) der Änderungen seit ``since``, die nicht geklärt sind.

        Das ist die Grundlage der Warnung; die Listen der Anwendung zeigen weiter alles.
        """
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT c.group_id, COUNT(*) AS number, MAX(c.at) AS latest FROM adwatch_changes c"
                " LEFT JOIN adwatch_cleared k ON k.group_id = c.group_id"
                " WHERE c.at >= ? AND (k.cleared_until IS NULL OR c.at > k.cleared_until)"
                " GROUP BY c.group_id",
                (to_db_timestamp(since),),
            ).fetchall()
        return {row["group_id"]: (row["number"], from_db_timestamp(row["latest"])) for row in rows}

    def cleared(self) -> dict[int, ClearMark]:
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT group_id, cleared_until, reason, set_at, set_by FROM adwatch_cleared"
            ).fetchall()
        return {
            row["group_id"]: ClearMark(
                from_db_timestamp(row["cleared_until"]),
                row["set_by"],
                from_db_timestamp(row["set_at"]),
                row["reason"],
            )
            for row in rows
        }

    def mark_cleared(
        self, group_id: int, until: datetime, *, by: str, now: datetime, reason: str = ""
    ) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT INTO adwatch_cleared (group_id, cleared_until, reason, set_at, set_by)"
                " VALUES (?, ?, ?, ?, ?) ON CONFLICT(group_id) DO UPDATE SET"
                " cleared_until = excluded.cleared_until, reason = excluded.reason,"
                " set_at = excluded.set_at, set_by = excluded.set_by",
                (group_id, to_db_timestamp(until), reason, to_db_timestamp(now), by),
            )

    def reopen(self, group_id: int) -> bool:
        with self._db.transaction() as conn:
            done = conn.execute("DELETE FROM adwatch_cleared WHERE group_id = ?", (group_id,))
            return done.rowcount > 0

    def purge(self, before: datetime) -> None:
        with self._db.transaction() as conn:
            conn.execute("DELETE FROM adwatch_changes WHERE at < ?", (to_db_timestamp(before),))
