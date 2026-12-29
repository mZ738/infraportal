"""Lesende Abfragen der Aufgaben.

``_SELECT`` und ``_task`` bilden eine Zeile von ``tasks`` samt Zählungen auf ``Task`` ab; die
schreibenden Teilklassen nutzen sie mit.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from datetime import date, datetime

from ...db import from_db_timestamp, to_db_timestamp
from ...teamrestrictions import restricted_sql
from ..models import (
    ChecklistItem,
    Comment,
    CommentNews,
    Contribution,
    Event,
    Mention,
    Person,
    Task,
)
from .base import TaskRepositoryBase

_ROLE_ADMIN = "admin"
_ACCESS_ROLES = frozenset({"user", "viewer"})


_SELECT = (
    "SELECT t.*, COALESCE(NULLIF(u.display_name, ''), u.username, '') AS assignee_name,"
    " (SELECT COUNT(*) FROM task_checklist c WHERE c.task_id = t.id) AS items_total,"
    " (SELECT COUNT(*) FROM task_checklist c WHERE c.task_id = t.id AND c.done = 1)"
    " AS items_done,"
    " (SELECT COUNT(*) FROM task_checklist c WHERE c.task_id = t.id AND c.ticket IS NOT NULL)"
    " AS ticket_items,"
    " (SELECT COUNT(*) FROM task_comments m WHERE m.task_id = t.id) AS comments,"
    " (SELECT group_concat(k.user_id) FROM task_contributors k WHERE k.task_id = t.id)"
    " AS contributor_ids,"
    " (SELECT group_concat(b.blocker_id) FROM task_blockers b WHERE b.task_id = t.id)"
    " AS blocker_ids,"
    " (SELECT e.kind FROM task_expiry e WHERE e.task_id = t.id LIMIT 1) AS auto_kind"
    " FROM tasks t LEFT JOIN users u ON u.id = t.assignee_id"
)
_ORDER = (
    " ORDER BY t.due_on IS NULL, t.due_on, t.priority = 'hoch' DESC, t.title COLLATE NOCASE, t.id"
)


def _day(value: str | None) -> date | None:
    return date.fromisoformat(value) if value else None


def _task(row: sqlite3.Row) -> Task:
    return Task(
        id=row["id"],
        title=row["title"],
        description=row["description"],
        team=row["team"],
        assignee_id=row["assignee_id"],
        assignee_name=row["assignee_name"] or "",
        status=row["status"],
        waiting_for=row["waiting_for"],
        due_on=_day(row["due_on"]),
        priority=row["priority"],
        tenants=row["tenants"],
        created_by=row["created_by"],
        created_at=from_db_timestamp(row["created_at"]),
        updated_at=from_db_timestamp(row["updated_at"]),
        done_at=from_db_timestamp(row["done_at"]) if row["done_at"] else None,
        items_total=row["items_total"],
        items_done=row["items_done"],
        comments=row["comments"],
        assigned_at=from_db_timestamp(row["assigned_at"]) if row["assigned_at"] else None,
        assigned_by_id=row["assigned_by_id"],
        recurrence=row["recurrence"],
        recurrence_day=row["recurrence_day"],
        follows_id=row["follows_id"],
        recurred_at=from_db_timestamp(row["recurred_at"]) if row["recurred_at"] else None,
        progress=row["progress"],
        contributor_ids=tuple(
            sorted(int(part) for part in str(row["contributor_ids"] or "").split(",") if part)
        ),
        start_on=_day(row["start_on"]),
        started_at=from_db_timestamp(row["started_at"]) if row["started_at"] else None,
        after_tickets=row["after_tickets"],
        ticket_items=row["ticket_items"],
        blocked_reason=row["blocked_reason"],
        blocker_ids=_ids(row["blocker_ids"]),
        blocked_ticket=row["blocked_ticket"],
        auto_kind=row["auto_kind"] or "",
    )


def _ids(value: object) -> tuple[int, ...]:
    return tuple(sorted(int(part) for part in str(value or "").split(",") if part))


def _like(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


class TaskQueries(TaskRepositoryBase):
    """Aufgaben, Personen, Checkliste, Kommentare und Verlauf lesen."""

    # --- Personen --------------------------------------------------------------------------

    def people(self, app_id: str) -> list[Person]:
        """Alle Benutzer mit Zugriff, Anmeldung, Sperre und Sachgebieten, nach Namen sortiert."""
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT id, username, display_name, role, last_login_at, disabled_at,"  # noqa: S608 - fester Ausdruck
                f" {restricted_sql('users')} AS teams_restricted FROM users"
                " ORDER BY COALESCE(NULLIF(display_name, ''), username) COLLATE NOCASE"
            ).fetchall()
            roles = {
                row["user_id"]: row["role"]
                for row in conn.execute(
                    "SELECT user_id, role FROM user_app_roles WHERE app = ?", (app_id,)
                )
            }
            teams: dict[int, list[str]] = {}
            for row in conn.execute("SELECT user_id, team FROM user_teams ORDER BY team"):
                teams.setdefault(row["user_id"], []).append(row["team"])
        found = []
        for row in rows:
            admin = row["role"] == _ROLE_ADMIN
            found.append(
                Person(
                    id=row["id"],
                    username=row["username"],
                    display_name=row["display_name"] or "",
                    has_access=admin or roles.get(row["id"]) in _ACCESS_ROLES,
                    logged_in=row["last_login_at"] is not None,
                    disabled=row["disabled_at"] is not None,
                    teams=tuple(teams.get(row["id"], ())),
                    restricted=bool(row["teams_restricted"]) and not admin,
                )
            )
        return found

    # --- Lesen -----------------------------------------------------------------------------

    def get(self, task_id: int) -> Task | None:
        with self._db.connect() as conn:
            row = conn.execute(_SELECT + " WHERE t.id = ?", (task_id,)).fetchone()
        return _task(row) if row else None

    def for_assignee(self, user_id: int) -> list[Task]:
        """Nicht erledigte Aufgaben einer Person, nach Fälligkeit."""
        with self._db.connect() as conn:
            rows = conn.execute(
                _SELECT + " WHERE t.assignee_id = ? AND t.status <> 'erledigt'" + _ORDER,
                (user_id,),
            ).fetchall()
        return [_task(row) for row in rows]

    def for_assignee_board(self, user_id: int, done_since: datetime) -> list[Task]:
        """Aufgaben einer Person für ihr Kanban (seit 3.63.0): die nicht erledigten und die,
        die seit ``done_since`` erledigt wurden; ältere stehen im Archiv."""
        with self._db.connect() as conn:
            rows = conn.execute(
                _SELECT + " WHERE t.assignee_id = ?"
                " AND (t.status <> 'erledigt' OR t.done_at >= ?)" + _ORDER,
                (user_id, to_db_timestamp(done_since)),
            ).fetchall()
        return [_task(row) for row in rows]

    def contributions(self, user_id: int) -> list[Contribution]:
        """Nicht erledigte Aufgaben, an denen ``user_id`` mitwirkt, nach Fälligkeit."""
        with self._db.connect() as conn:
            rows = conn.execute(
                _SELECT  # noqa: S608 - nur die Konstanten _SELECT und _ORDER
                + " WHERE t.id IN (SELECT k.task_id FROM task_contributors k"
                " WHERE k.user_id = ?) AND t.status <> 'erledigt'" + _ORDER,
                (user_id,),
            ).fetchall()
            added = {
                row["task_id"]: (row["added_at"], row["added_by_id"])
                for row in conn.execute(
                    "SELECT task_id, added_at, added_by_id FROM task_contributors"
                    " WHERE user_id = ?",
                    (user_id,),
                )
            }
        return [
            Contribution(_task(row), from_db_timestamp(added[row["id"]][0]), added[row["id"]][1])
            for row in rows
            if row["id"] in added
        ]

    def for_team(self, team: str, done_since: datetime) -> list[Task]:
        """Aufgaben eines Sachgebiets ohne die archivierten (erledigt vor ``done_since``)."""
        with self._db.connect() as conn:
            rows = conn.execute(
                _SELECT + " WHERE t.team = ? COLLATE NOCASE"
                " AND (t.status <> 'erledigt' OR t.done_at >= ?)" + _ORDER,
                (team, to_db_timestamp(done_since)),
            ).fetchall()
        return [_task(row) for row in rows]

    def due_between(self, first: date, last: date) -> list[Task]:
        """Nicht erledigte Aufgaben mit Fälligkeit von ``first`` bis ``last`` (beide
        eingeschlossen), über alle sichtbaren Sachgebiete: für den Kalender des Portals."""
        with self._db.connect() as conn:
            rows = conn.execute(
                _SELECT + " WHERE t.due_on BETWEEN ? AND ? AND t.status <> 'erledigt'" + _ORDER,
                (first.isoformat(), last.isoformat()),
            ).fetchall()
        return [_task(row) for row in rows]

    def teams(self) -> list[str]:
        """Sachgebiete, in denen es (sichtbare) Aufgaben gibt."""
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT DISTINCT team FROM tasks ORDER BY team COLLATE NOCASE"
            ).fetchall()
        return [row[0] for row in rows]

    def archive(
        self, done_before: datetime, query: str, offset: int, limit: int
    ) -> tuple[int, list[Task]]:
        """Erledigte Aufgaben, die vor ``done_before`` erledigt wurden, neueste zuerst."""
        where = " WHERE t.status = 'erledigt' AND t.done_at < ?"
        params: list[object] = [to_db_timestamp(done_before)]
        text = " ".join(query.split())
        if text:
            where += (
                " AND (t.title LIKE ? ESCAPE '\\' OR t.description LIKE ? ESCAPE '\\'"
                " OR t.team LIKE ? ESCAPE '\\' OR t.tenants LIKE ? ESCAPE '\\')"
            )
            params += [_like(text)] * 4
        with self._db.connect() as conn:
            total = conn.execute(
                "SELECT COUNT(*) FROM tasks t" + where,  # noqa: S608
                params,
            ).fetchone()[0]
            rows = conn.execute(
                _SELECT + where + " ORDER BY t.done_at DESC, t.id DESC LIMIT ? OFFSET ?",
                [*params, limit, offset],
            ).fetchall()
        return total, [_task(row) for row in rows]

    def checklist(self, task_id: int) -> list[ChecklistItem]:
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT id, position, text, done, ticket FROM task_checklist WHERE task_id = ?"
                " ORDER BY position, id",
                (task_id,),
            ).fetchall()
        return [
            ChecklistItem(r["id"], r["position"], r["text"], bool(r["done"]), r["ticket"])
            for r in rows
        ]

    def comments(self, task_id: int) -> list[Comment]:
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT id, author_id, author_name, text, created_at FROM task_comments"
                " WHERE task_id = ? ORDER BY id",
                (task_id,),
            ).fetchall()
            mentions: dict[int, list[Mention]] = {}
            for m in conn.execute(
                "SELECT comment_id, start, length, user_id FROM task_comment_mentions"
                " WHERE comment_id IN (SELECT id FROM task_comments WHERE task_id = ?)"
                " ORDER BY comment_id, start",
                (task_id,),
            ):
                mentions.setdefault(m["comment_id"], []).append(
                    Mention(m["start"], m["length"], m["user_id"])
                )
        return [
            Comment(
                r["id"],
                r["author_id"],
                r["author_name"],
                r["text"],
                from_db_timestamp(r["created_at"]),
                tuple(mentions.get(r["id"], ())),
            )
            for r in rows
        ]

    def comment_news(self, user_id: int, since: datetime) -> list[CommentNews]:
        """Kommentare anderer seit ``since`` an Aufgaben, die ``user_id`` zugewiesen sind."""
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT c.task_id, c.author_name FROM task_comments c"
                " JOIN tasks t ON t.id = c.task_id"
                " WHERE t.assignee_id = ? AND c.created_at > ?"
                " AND (c.author_id IS NULL OR c.author_id <> ?)"
                " ORDER BY c.created_at, c.id",
                (user_id, to_db_timestamp(since), user_id),
            ).fetchall()
            authors: dict[int, list[str]] = {}
            for row in rows:
                authors.setdefault(row["task_id"], []).append(row["author_name"] or "")
            found = []
            for task_id, names in authors.items():
                task = conn.execute(_SELECT + " WHERE t.id = ?", (task_id,)).fetchone()
                if task is not None:
                    unique = tuple(dict.fromkeys(name for name in names if name))
                    found.append(CommentNews(_task(task), len(names), unique))
        return found

    def referring(self, refs: Sequence[tuple[str, int]]) -> list[Task]:
        """Aufgaben, die auf einen dieser Einträge verweisen (Präfix, Nummer): offene zuerst."""
        if not refs:
            return []
        where = " OR ".join("(l.kind = ? AND l.target_id = ?)" for _ in refs)
        params = [value for ref in refs for value in ref]
        with self._db.connect() as conn:
            rows = conn.execute(
                _SELECT + " WHERE t.id IN (SELECT l.task_id FROM task_links l"  # noqa: S608
                f" WHERE {where}) ORDER BY t.status = 'erledigt', t.due_on IS NULL, t.due_on,"
                " t.title COLLATE NOCASE, t.id LIMIT 200",
                params,
            ).fetchall()
        return [_task(row) for row in rows]

    def successor(self, task_id: int) -> Task | None:
        """Die Folgeaufgabe einer wiederkehrenden Aufgabe, falls es sie (sichtbar) gibt."""
        with self._db.connect() as conn:
            row = conn.execute(
                _SELECT + " WHERE t.follows_id = ? ORDER BY t.id LIMIT 1", (task_id,)
            ).fetchone()
        return _task(row) if row else None

    def comment(self, task_id: int, comment_id: int) -> Comment | None:
        return next((c for c in self.comments(task_id) if c.id == comment_id), None)

    def events(self, task_id: int) -> list[Event]:
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT at, actor, field, old_value, new_value FROM task_events"
                " WHERE task_id = ? ORDER BY id DESC",
                (task_id,),
            ).fetchall()
        return [
            Event(
                from_db_timestamp(r["at"]), r["actor"], r["field"], r["old_value"], r["new_value"]
            )
            for r in rows
        ]
