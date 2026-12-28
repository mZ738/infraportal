"""Blockieren und Freigeben von Aufgaben (seit 3.65.0, Ticket seit 3.70.0).

Eine Blockade hängt an Aufgaben (``task_blockers``) und höchstens einem Ticket. Ist alles
erledigt, hebt das Portal sie auf (``release``, ``release_tickets``) und vermerkt das als
Kommentar. ``_unblock`` nutzt auch das Erledigen im Kern (``repositories/tasks.py``) in dessen
Transaktion.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping, Sequence
from datetime import datetime

from ... import teamscope
from ...db import to_db_timestamp
from ..models import (
    BLOCKABLE,
    FIELD_BLOCKED,
    MAX_BLOCKED_REASON,
    MAX_BLOCKERS,
    PORTAL_AUTHOR,
    STATUS_DONE,
    BlockError,
    Task,
)
from ..repositories.base import TaskRepositoryBase
from ..repositories.queries import _SELECT, _task

_BLOCKED_BY = (
    " WHERE t.blocked_reason <> ''"
    " AND t.id IN (SELECT task_id FROM task_blockers WHERE blocker_id = ?)"
)


def _blocked_text(reason: str, blocker_ids: Sequence[int], ticket: int | None = None) -> str:
    """Für den Verlauf: Grund und, falls vorhanden, die Aufgaben als Verweise und das Ticket."""
    if not reason:
        return ""
    parts = []
    if blocker_ids:
        parts.append("abhängig von " + ", ".join(f"#tasks/{number}" for number in blocker_ids))
    if ticket is not None:
        parts.append(f"wartet auf Ticket {ticket}")
    return reason + (f" ({'; '.join(parts)})" if parts else "")


class TaskBlocking(TaskRepositoryBase):
    """Blockade setzen, ändern, aufheben und nach dem Erledigen freigeben."""

    # --- Blockiert (seit 3.65.0) -------------------------------------------------------------

    def set_blocked(
        self,
        task: Task,
        reason: str,
        blocker_ids: Sequence[int],
        *,
        actor: str,
        now: datetime,
        ticket: int | None = None,
    ) -> None:
        """Blockade setzen oder ändern; ein leerer Grund hebt sie auf. ``ticket`` (seit
        3.70.0) ist ein Ticket in Azure DevOps, auf das sie wartet.

        ``blocker_ids`` sind Aufgaben, von denen die Blockade abhängt (höchstens
        ``MAX_BLOCKERS``, nicht die Aufgabe selbst, keine erledigte, kein Ring). Ob die
        Person sie sehen darf, prüft die Oberfläche. Fehler: :class:`BlockError`."""
        reason = " ".join(reason.split())
        wanted = sorted(set(blocker_ids))
        if not reason:
            if task.blocked:
                with self._db.transaction() as conn:
                    self._unblock(conn, task, actor, now)
            return
        if task.status not in BLOCKABLE:
            raise BlockError("blocked_state")
        if len(reason) > MAX_BLOCKED_REASON:
            raise BlockError("blocked_long")
        if len(wanted) > MAX_BLOCKERS:
            raise BlockError("blocked_many")
        if task.id in wanted:
            raise BlockError("blocked_self")
        with self._db.transaction() as conn:
            for blocker_id in wanted:
                row = conn.execute(
                    "SELECT status FROM tasks WHERE id = ?", (blocker_id,)
                ).fetchone()
                if row is None:
                    raise BlockError("blocked_missing")
                if row["status"] == STATUS_DONE:
                    raise BlockError("blocked_done")
                if task.id in self._depends_on(conn, blocker_id):
                    raise BlockError("blocked_ring")
            if (
                reason == task.blocked_reason
                and wanted == list(task.blocker_ids)
                and ticket == task.blocked_ticket
            ):
                return
            conn.execute(
                "UPDATE tasks SET blocked_reason = ?, blocked_ticket = ?, updated_at = ?"
                " WHERE id = ?",
                (reason, ticket, to_db_timestamp(now), task.id),
            )
            conn.execute("DELETE FROM task_blockers WHERE task_id = ?", (task.id,))
            conn.executemany(
                "INSERT INTO task_blockers (task_id, blocker_id) VALUES (?, ?)",
                [(task.id, blocker_id) for blocker_id in wanted],
            )
            self._event(
                conn, task.id, now, actor, FIELD_BLOCKED,
                _blocked_text(task.blocked_reason, task.blocker_ids, task.blocked_ticket)
                or "nein",
                _blocked_text(reason, tuple(wanted), ticket),
            )  # fmt: skip

    @staticmethod
    def _depends_on(conn: sqlite3.Connection, task_id: int) -> set[int]:
        """Alle Aufgaben, von denen ``task_id`` über Blockaden abhängt, auch mittelbar."""
        seen: set[int] = set()
        todo = [task_id]
        while todo:
            current = todo.pop()
            for row in conn.execute(
                "SELECT blocker_id FROM task_blockers WHERE task_id = ?", (current,)
            ):
                if row[0] not in seen:
                    seen.add(row[0])
                    todo.append(row[0])
        return seen

    def _unblock(self, conn: sqlite3.Connection, task: Task, actor: str, now: datetime) -> None:
        conn.execute(
            "UPDATE tasks SET blocked_reason = '', blocked_ticket = NULL, updated_at = ?"
            " WHERE id = ?",
            (to_db_timestamp(now), task.id),
        )
        conn.execute("DELETE FROM task_blockers WHERE task_id = ?", (task.id,))
        self._event(
            conn, task.id, now, actor, FIELD_BLOCKED,
            _blocked_text(task.blocked_reason, task.blocker_ids, task.blocked_ticket),
            "aufgehoben",
        )  # fmt: skip

    def release(self, done_id: int, *, now: datetime) -> list[int]:
        """Nach dem Erledigen von ``done_id``: Blockaden aufheben, deren Aufgaben jetzt alle
        erledigt sind, mit Kommentar des Portals. Läuft ohne Sachgebiets-Einschränkung, weil
        die blockierte Aufgabe in einem fremden Sachgebiet liegen kann; Fehler hier dürfen
        das Erledigen nicht zurücknehmen und kommen deshalb in eine eigene Transaktion.
        Liefert die Nummern der freigegebenen Aufgaben."""
        freed: list[int] = []
        with teamscope.unrestricted(), self._db.transaction() as conn:
            rows = conn.execute(_SELECT + _BLOCKED_BY, (done_id,)).fetchall()
            for row in rows:
                task = _task(row)
                if task.blocked_ticket is not None:
                    # Seit 3.70.0: Das Ticket hebt die Blockade auf (release_tickets).
                    continue
                left = conn.execute(
                    "SELECT COUNT(*) FROM task_blockers b JOIN tasks d ON d.id = b.blocker_id"
                    " WHERE b.task_id = ? AND d.status <> ?",
                    (task.id, STATUS_DONE),
                ).fetchone()[0]
                if left:
                    continue
                self._unblock(conn, task, PORTAL_AUTHOR, now)
                done = ", ".join(f"#tasks/{number}" for number in task.blocker_ids)
                conn.execute(
                    "INSERT INTO task_comments (task_id, author_id, author_name, text, created_at)"
                    " VALUES (?, NULL, ?, ?, ?)",
                    (
                        task.id,
                        PORTAL_AUTHOR,
                        f"Blockade aufgehoben: {done} erledigt. Grund war: {task.blocked_reason}",
                        to_db_timestamp(now),
                    ),
                )
                self._relink(conn, task.id)
                freed.append(task.id)
        return freed

    def blocked_tickets(self) -> list[int]:
        """Seit 3.70.0: Tickets, auf die blockierte Aufgaben warten, aufsteigend."""
        with teamscope.unrestricted(), self._db.connect() as conn:
            return [
                row[0]
                for row in conn.execute(
                    "SELECT DISTINCT blocked_ticket FROM tasks WHERE blocked_reason <> ''"
                    " AND blocked_ticket IS NOT NULL ORDER BY blocked_ticket"
                )
            ]

    def release_tickets(
        self, closed: Mapping[int, bool], *, now: datetime, task_id: int | None = None
    ) -> list[int]:
        """Seit 3.70.0: Blockaden, deren Ticket laut ``closed`` erledigt oder geschlossen ist.
        Ist keine abhängige Aufgabe mehr offen, hebt das Portal die Blockade auf, sonst wartet
        sie nur noch auf die Aufgaben. Beides vermerkt ein Kommentar des Portals. Läuft ohne
        Sachgebiets-Einschränkung wie :meth:`release`. Liefert die freigegebenen Aufgaben."""
        finished = {number for number, done in closed.items() if done}
        if not finished:
            return []
        freed: list[int] = []
        where = " WHERE t.blocked_reason <> '' AND t.blocked_ticket IS NOT NULL"
        params: tuple[int, ...] = ()
        if task_id is not None:
            where += " AND t.id = ?"
            params = (task_id,)
        with teamscope.unrestricted(), self._db.transaction() as conn:
            for row in conn.execute(_SELECT + where, params).fetchall():
                task = _task(row)
                if task.blocked_ticket not in finished:
                    continue
                open_ids = [
                    r[0]
                    for r in conn.execute(
                        "SELECT b.blocker_id FROM task_blockers b JOIN tasks d"
                        " ON d.id = b.blocker_id WHERE b.task_id = ? AND d.status <> ?"
                        " ORDER BY b.blocker_id",
                        (task.id, STATUS_DONE),
                    )
                ]
                ticket = task.blocked_ticket
                if open_ids:
                    conn.execute(
                        "UPDATE tasks SET blocked_ticket = NULL, updated_at = ? WHERE id = ?",
                        (to_db_timestamp(now), task.id),
                    )
                    self._event(
                        conn, task.id, now, PORTAL_AUTHOR, FIELD_BLOCKED,
                        _blocked_text(task.blocked_reason, task.blocker_ids, ticket),
                        _blocked_text(task.blocked_reason, task.blocker_ids),
                    )  # fmt: skip
                    waiting = ", ".join(f"#tasks/{number}" for number in open_ids)
                    text = f"Ticket {ticket} ist erledigt. Die Blockade wartet noch auf {waiting}."
                else:
                    self._unblock(conn, task, PORTAL_AUTHOR, now)
                    text = (
                        f"Blockade aufgehoben: Ticket {ticket} ist erledigt. "
                        f"Grund war: {task.blocked_reason}"
                    )
                    freed.append(task.id)
                conn.execute(
                    "INSERT INTO task_comments (task_id, author_id, author_name, text, created_at)"
                    " VALUES (?, NULL, ?, ?, ?)",
                    (task.id, PORTAL_AUTHOR, text, to_db_timestamp(now)),
                )
                self._relink(conn, task.id)
        return freed
