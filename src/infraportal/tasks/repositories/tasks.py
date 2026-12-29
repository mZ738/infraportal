"""Kern der Aufgaben: anlegen, bearbeiten, Status, Personen, löschen.

Erledigen legt in derselben Transaktion die Folgeaufgabe an (``services/recurrence.py``) und hebt
die eigene Blockade auf; danach gibt ``release`` (``services/blocking.py``) in einer eigenen
Transaktion die Aufgaben frei, die nur noch auf diese gewartet haben.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from datetime import date, datetime

from ...db import inserted_id, to_db_timestamp
from ..models import (
    FIELD_ASSIGNEE,
    FIELD_CONTRIBUTOR_ADDED,
    FIELD_CONTRIBUTOR_REMOVED,
    FIELD_CREATED,
    FIELD_DUE,
    FIELD_PROGRESS,
    FIELD_START,
    FIELD_STATUS,
    MAX_CONTRIBUTORS,
    MAX_ITEMS,
    NOBODY,
    PROGRESS_CHOICES,
    STATUS_DONE,
    STATUS_OPEN,
    STATUS_TITLES,
    STATUS_WAITING,
    LimitError,
    Task,
    TaskInput,
    percent_text,
)
from ..services.blocking import TaskBlocking
from ..services.recurrence import TaskRecurrence, _anchor


class TaskCore(TaskBlocking, TaskRecurrence):
    """Aufgaben anlegen, bearbeiten und löschen; Status, Personen und Fortschritt."""

    def create(
        self,
        data: TaskInput,
        *,
        actor: str,
        now: datetime,
        actor_id: int | None = None,
        today: date | None = None,
        items: Sequence[str] = (),
    ) -> int:
        """``today`` (Tag in der Zeitzone des Portals) braucht nur die Folgeaufgabe einer
        wiederkehrenden Aufgabe, die gleich als erledigt angelegt wird. ``items`` sind Punkte
        der Checkliste aus einer Vorlage (seit 3.63.0), höchstens ``MAX_ITEMS``."""
        if len(items) > MAX_ITEMS:
            raise LimitError(f"Höchstens {MAX_ITEMS} Punkte je Aufgabe.")
        stamp = to_db_timestamp(now)
        assigned = data.assignee_id is not None
        with self._db.transaction() as conn:
            cursor = conn.execute(
                "INSERT INTO tasks (title, description, team, assignee_id, status, waiting_for,"
                " due_on, priority, tenants, created_by, created_at, updated_at, done_at,"
                " assigned_at, assigned_by_id, recurrence, recurrence_day, start_on, started_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    data.title,
                    data.description,
                    data.team,
                    data.assignee_id,
                    data.status,
                    data.waiting_for if data.status == STATUS_WAITING else "",
                    data.due_on.isoformat() if data.due_on else None,
                    data.priority,
                    data.tenants,
                    actor,
                    stamp,
                    stamp,
                    stamp if data.status == STATUS_DONE else None,
                    stamp if assigned else None,
                    actor_id if assigned else None,
                    data.recurrence,
                    _anchor(data.recurrence, data.due_on),
                    data.start_on.isoformat() if data.start_on else None,
                    stamp if data.status != STATUS_OPEN else None,
                ),
            )
            task_id = inserted_id(cursor)
            self._event(conn, task_id, now, actor, FIELD_CREATED, "", "")
            for user_id in sorted(set(data.contributor_ids or ()) - {data.assignee_id}):
                conn.execute(
                    "INSERT INTO task_contributors (task_id, user_id, added_at, added_by_id)"
                    " VALUES (?, ?, ?, ?)",
                    (task_id, user_id, stamp, actor_id),
                )
            conn.executemany(
                "INSERT INTO task_checklist (task_id, position, text) VALUES (?, ?, ?)",
                [(task_id, position, text) for position, text in enumerate(items, start=1)],
            )
            self._relink(conn, task_id)
            if data.status == STATUS_DONE:
                self._recur(conn, task_id, actor, now, actor_id, today)
        return task_id

    def update(
        self,
        task: Task,
        data: TaskInput,
        *,
        actor: str,
        now: datetime,
        labels: dict[int, str],
        actor_id: int | None = None,
        today: date | None = None,
    ) -> int | None:
        """Alle Felder speichern; Status, verantwortliche Person, Mitwirkende, Fälligkeit und
        Wiederholung kommen in den Verlauf. Liefert die Nummer der Folgeaufgabe, wenn dabei
        eine entstand."""
        return self.update_many(
            [(task, data)], actor=actor, now=now, labels=labels, actor_id=actor_id, today=today
        ).get(task.id)

    def update_many(
        self,
        changes: Sequence[tuple[Task, TaskInput]],
        *,
        actor: str,
        now: datetime,
        labels: dict[int, str],
        actor_id: int | None = None,
        today: date | None = None,
    ) -> dict[int, int]:
        """Mehrere Aufgaben in einer Transaktion speichern (Sammeländerung), jede wie
        :meth:`update`. Liefert je erledigter Aufgabe die Nummer ihrer Folgeaufgabe, wenn dabei
        eine entstand."""
        successors: dict[int, int] = {}
        with self._db.transaction() as conn:
            for task, data in changes:
                successor = self._update(conn, task, data, actor, now, labels, actor_id, today)
                if successor is not None:
                    successors[task.id] = successor
        for task, data in changes:
            if data.status == STATUS_DONE and not task.is_done:
                self.release(task.id, now=now)
        return successors

    def _update(
        self,
        conn: sqlite3.Connection,
        task: Task,
        data: TaskInput,
        actor: str,
        now: datetime,
        labels: dict[int, str],
        actor_id: int | None,
        today: date | None,
    ) -> int | None:
        conn.execute(
            "UPDATE tasks SET title = ?, description = ?, team = ?, priority = ?,"
            " tenants = ?, updated_at = ? WHERE id = ?",
            (
                data.title,
                data.description,
                data.team,
                data.priority,
                data.tenants,
                to_db_timestamp(now),
                task.id,
            ),
        )
        self._status(conn, task, data.status, data.waiting_for, actor, now)
        self._assignee(conn, task, data.assignee_id, actor, now, labels, actor_id)
        if data.contributor_ids is not None:
            wanted = set(data.contributor_ids)
            if data.assignee_id != task.assignee_id:
                # Die bisher verantwortliche Person hat _assignee gerade eingetragen; das
                # Formular kennt sie noch nicht und nähme sie sonst gleich wieder heraus.
                former = task.assignee_id
                if former is not None and former in self._contributor_ids(conn, task.id):
                    wanted.add(former)
            self._contributors(
                conn, task.id, sorted(wanted), data.assignee_id, actor, now, labels,
                actor_id,
            )  # fmt: skip
        if data.due_on != task.due_on:
            conn.execute(
                "UPDATE tasks SET due_on = ? WHERE id = ?",
                (data.due_on.isoformat() if data.due_on else None, task.id),
            )
            self._event(
                conn,
                task.id,
                now,
                actor,
                FIELD_DUE,
                task.due_on.strftime("%d.%m.%Y") if task.due_on else "ohne",
                data.due_on.strftime("%d.%m.%Y") if data.due_on else "ohne",
            )
        if data.start_on != task.start_on:
            conn.execute(
                "UPDATE tasks SET start_on = ? WHERE id = ?",
                (data.start_on.isoformat() if data.start_on else None, task.id),
            )
            self._event(
                conn,
                task.id,
                now,
                actor,
                FIELD_START,
                task.start_on.strftime("%d.%m.%Y") if task.start_on else "ohne",
                data.start_on.strftime("%d.%m.%Y") if data.start_on else "ohne",
            )
        self._recurrence(conn, task, data.recurrence, data.due_on, actor, now)
        self._relink(conn, task.id)
        if data.status == STATUS_DONE and not task.is_done:
            return self._recur(conn, task.id, actor, now, actor_id, today)
        return None

    def _status(
        self,
        conn: sqlite3.Connection,
        task: Task,
        status: str,
        waiting_for: str,
        actor: str,
        now: datetime,
    ) -> None:
        waiting = waiting_for if status == STATUS_WAITING else ""
        if status == task.status and waiting == task.waiting_for:
            return
        if status != task.status:
            done_at = to_db_timestamp(now) if status == STATUS_DONE else None
        else:
            done_at = to_db_timestamp(task.done_at) if task.done_at else None
        conn.execute(
            "UPDATE tasks SET status = ?, waiting_for = ?, done_at = ?, updated_at = ?"
            " WHERE id = ?",
            (status, waiting, done_at, to_db_timestamp(now), task.id),
        )
        if status != STATUS_OPEN and task.started_at is None:
            # Seit 3.51.0: Beginn für den Zeitstrahl, wenn das Feld „Beginn“ leer ist.
            conn.execute(
                "UPDATE tasks SET started_at = ? WHERE id = ? AND started_at IS NULL",
                (to_db_timestamp(now), task.id),
            )
        if status != task.status:
            new = STATUS_TITLES[status] + (f" ({waiting})" if waiting else "")
            self._event(conn, task.id, now, actor, FIELD_STATUS, STATUS_TITLES[task.status], new)
        if task.blocked and status == STATUS_DONE:
            self._unblock(conn, task, actor, now)

    def _assignee(
        self,
        conn: sqlite3.Connection,
        task: Task,
        assignee_id: int | None,
        actor: str,
        now: datetime,
        labels: dict[int, str],
        actor_id: int | None = None,
    ) -> None:
        if assignee_id == task.assignee_id:
            return
        stamp = to_db_timestamp(now)
        conn.execute(
            "UPDATE tasks SET assignee_id = ?, updated_at = ?, assigned_at = ?,"
            " assigned_by_id = ? WHERE id = ?",
            (
                assignee_id,
                stamp,
                stamp if assignee_id is not None else None,
                actor_id if assignee_id is not None else None,
                task.id,
            ),
        )
        old = task.assignee_name or NOBODY
        new = labels.get(assignee_id, "") if assignee_id is not None else NOBODY
        self._event(conn, task.id, now, actor, FIELD_ASSIGNEE, old, new or NOBODY)
        if assignee_id is not None:
            # Wer verantwortlich wird, wirkt nicht zusätzlich mit.
            gone = conn.execute(
                "DELETE FROM task_contributors WHERE task_id = ? AND user_id = ?",
                (task.id, assignee_id),
            )
            if gone.rowcount:
                self._event(
                    conn, task.id, now, actor, FIELD_CONTRIBUTOR_REMOVED,
                    labels.get(assignee_id, ""), "jetzt verantwortlich",
                )  # fmt: skip
        self._keep_former(conn, task, assignee_id, actor, now, labels, actor_id)

    def _keep_former(
        self,
        conn: sqlite3.Connection,
        task: Task,
        assignee_id: int | None,
        actor: str,
        now: datetime,
        labels: dict[int, str],
        actor_id: int | None,
    ) -> None:
        """Wer verantwortlich war, wirkt danach mit. Nicht bei
        gesperrten Benutzern und nicht über die Obergrenze hinaus; entfernen lässt sich die
        Person wie alle Mitwirkenden."""
        former = task.assignee_id
        if former is None or assignee_id is None:
            return
        count = conn.execute(
            "SELECT COUNT(*) FROM task_contributors WHERE task_id = ?", (task.id,)
        ).fetchone()[0]
        if count >= MAX_CONTRIBUTORS:
            return
        added = conn.execute(
            "INSERT OR IGNORE INTO task_contributors (task_id, user_id, added_at, added_by_id)"
            " SELECT ?, id, ?, ? FROM users WHERE id = ? AND disabled_at IS NULL",
            (task.id, to_db_timestamp(now), actor_id, former),
        )
        if added.rowcount:
            self._event(
                conn, task.id, now, actor, FIELD_CONTRIBUTOR_ADDED,
                "war verantwortlich", labels.get(former, "") or task.assignee_name,
            )  # fmt: skip

    @staticmethod
    def _contributor_ids(conn: sqlite3.Connection, task_id: int) -> set[int]:
        rows = conn.execute(
            "SELECT user_id FROM task_contributors WHERE task_id = ?", (task_id,)
        ).fetchall()
        return {int(row[0]) for row in rows}

    def _contributors(
        self,
        conn: sqlite3.Connection,
        task_id: int,
        wanted: Sequence[int],
        assignee_id: int | None,
        actor: str,
        now: datetime,
        labels: dict[int, str],
        actor_id: int | None,
    ) -> None:
        """Mitwirkende auf ``wanted`` bringen (ohne die verantwortliche Person), mit Verlauf."""
        rows = conn.execute(
            "SELECT user_id FROM task_contributors WHERE task_id = ?", (task_id,)
        ).fetchall()
        before = {row[0] for row in rows}
        keep = set(wanted) - {assignee_id}
        if len(keep) > MAX_CONTRIBUTORS:
            raise LimitError(f"Höchstens {MAX_CONTRIBUTORS} Mitwirkende je Aufgabe.")
        for user_id in sorted(before - keep):
            conn.execute(
                "DELETE FROM task_contributors WHERE task_id = ? AND user_id = ?",
                (task_id, user_id),
            )
            self._event(
                conn, task_id, now, actor, FIELD_CONTRIBUTOR_REMOVED, labels.get(user_id, ""), ""
            )
        for user_id in sorted(keep - before):
            conn.execute(
                "INSERT INTO task_contributors (task_id, user_id, added_at, added_by_id)"
                " VALUES (?, ?, ?, ?)",
                (task_id, user_id, to_db_timestamp(now), actor_id),
            )
            self._event(
                conn, task_id, now, actor, FIELD_CONTRIBUTOR_ADDED, "", labels.get(user_id, "")
            )
        if before != keep:
            self._touch(conn, task_id, now)

    def add_contributor(
        self,
        task: Task,
        user_id: int,
        *,
        actor: str,
        now: datetime,
        labels: dict[int, str],
        actor_id: int | None = None,
    ) -> bool:
        """False, wenn die Person schon mitwirkt oder verantwortlich ist."""
        if task.involves(user_id):
            return False
        wanted = (*task.contributor_ids, user_id)
        with self._db.transaction() as conn:
            self._contributors(
                conn, task.id, wanted, task.assignee_id, actor, now, labels, actor_id
            )
        return True

    def remove_contributor(
        self, task: Task, user_id: int, *, actor: str, now: datetime, labels: dict[int, str]
    ) -> bool:
        if user_id not in task.contributor_ids:
            return False
        wanted = tuple(uid for uid in task.contributor_ids if uid != user_id)
        with self._db.transaction() as conn:
            self._contributors(conn, task.id, wanted, task.assignee_id, actor, now, labels, None)
        return True

    def set_progress(self, task: Task, value: int, *, actor: str, now: datetime) -> None:
        """Fortschritt von Hand setzen (nur Zehnerschritte); ob das erlaubt ist (keine
        Checkliste, nicht erledigt), prüft die Oberfläche."""
        if value not in PROGRESS_CHOICES:
            raise ValueError("Fortschritt nur in Zehnerschritten von 0 bis 100.")
        if value == task.progress:
            return
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE tasks SET progress = ?, updated_at = ? WHERE id = ?",
                (value, to_db_timestamp(now), task.id),
            )
            self._event(
                conn, task.id, now, actor, FIELD_PROGRESS,
                percent_text(task.progress), percent_text(value),
            )  # fmt: skip

    def set_status(
        self,
        task: Task,
        status: str,
        waiting_for: str,
        *,
        actor: str,
        now: datetime,
        actor_id: int | None = None,
        today: date | None = None,
    ) -> int | None:
        """Liefert die Nummer der Folgeaufgabe, wenn das Erledigen eine angelegt hat."""
        successor = None
        with self._db.transaction() as conn:
            self._status(conn, task, status, waiting_for, actor, now)
            if status == STATUS_DONE and not task.is_done:
                successor = self._recur(conn, task.id, actor, now, actor_id, today)
        if status == STATUS_DONE and not task.is_done:
            self.release(task.id, now=now)
        return successor

    def set_assignee(
        self,
        task: Task,
        assignee_id: int | None,
        *,
        actor: str,
        now: datetime,
        labels: dict[int, str],
        actor_id: int | None = None,
    ) -> None:
        with self._db.transaction() as conn:
            self._assignee(conn, task, assignee_id, actor, now, labels, actor_id)

    def delete(self, task_id: int) -> None:
        with self._db.transaction() as conn:
            conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
