"""Tickets an einer Aufgabe (seit 3.51.0 und 3.59.0).

Zwei Arten: Punkte der Checkliste, die an ein Ticket gebunden sind und die das Portal abhakt
(``sync_ticket_items``), und von Hand vermerkte Ticketnummern (``task_tickets``). Hakt ein
Ticket den letzten offenen Punkt ab, gilt ``after_tickets`` der Aufgabe; das Erledigen läuft
dabei über den Kern in derselben Transaktion wie der Haken.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime

from ...db import from_db_timestamp, to_db_timestamp
from ..models import (
    AFTER_DONE,
    AFTER_NOTHING,
    AFTER_TITLES,
    FIELD_AFTER_TICKETS,
    FIELD_TICKET,
    FIELD_TICKET_NOTED,
    FIELD_TICKET_REMOVED,
    MAX_ITEM,
    MAX_ITEMS,
    MAX_TICKETS,
    PORTAL_AUTHOR,
    REVIEW_PERCENT,
    STATUS_DONE,
    LimitError,
    NotedTicket,
    Task,
    TicketItem,
)
from .checklist import TaskChecklist
from .queries import _SELECT, TaskQueries, _task
from .tasks import TaskCore


class TaskTickets(TaskQueries, TaskCore, TaskChecklist):
    """Tickets als Punkte der Checkliste, Abgleich mit ihrem Zustand, vermerkte Tickets."""

    # --- Tickets als Punkte der Checkliste (seit 3.59.0) ------------------------------------

    def add_ticket_item(
        self, task_id: int, number: int, text: str, *, now: datetime, actor: str = ""
    ) -> bool:
        """Einen Punkt anlegen, der an das Ticket ``number`` gebunden ist. False, wenn die
        Aufgabe schon einen Punkt zu diesem Ticket hat; ``LimitError`` bei voller Checkliste."""
        with self._db.transaction() as conn:
            before = self._shown(conn, task_id)
            rows = conn.execute(
                "SELECT ticket, position FROM task_checklist WHERE task_id = ?", (task_id,)
            ).fetchall()
            if any(row["ticket"] == number for row in rows):
                return False
            if len(rows) >= MAX_ITEMS:
                raise LimitError(f"Höchstens {MAX_ITEMS} Punkte je Aufgabe.")
            top = max((row["position"] for row in rows), default=0)
            conn.execute(
                "INSERT INTO task_checklist (task_id, position, text, ticket) VALUES (?, ?, ?, ?)",
                (task_id, top + 1, text[:MAX_ITEM], number),
            )
            self._touch(conn, task_id, now)
            self._progress_moved(conn, task_id, before, now, actor)
        return True

    def ticket_options(
        self,
        task_id: int,
        number: int,
        title: str,
        *,
        as_item: bool,
        after: str | None,
        actor: str,
        now: datetime,
    ) -> bool:
        """Auswahl aus „Ticket anlegen“ und „Ticket vermerken“ anwenden: das Ticket als Punkt
        der Checkliste (``as_item``) und, wenn ``after`` nicht None ist, die Einstellung der
        Aufgabe. False, wenn der Punkt nicht mehr in die Checkliste passt."""
        fits = True
        if as_item:
            text = f"Ticket #{number}: {title}" if title else f"Ticket #{number}"
            try:
                self.add_ticket_item(task_id, number, text, now=now, actor=actor)
            except LimitError:
                fits = False
        task = self.get(task_id)
        if after is not None and task is not None:
            self.set_after_tickets(task, after, actor=actor, now=now)
        return fits

    def set_after_tickets(self, task: Task, value: str, *, actor: str, now: datetime) -> None:
        """Was geschieht, wenn ein Ticket den letzten offenen Punkt abhakt (``AFTER_TITLES``)."""
        if value not in AFTER_TITLES:
            raise ValueError("Unbekannte Auswahl.")
        if value == task.after_tickets:
            return
        with self._db.transaction() as conn:
            before = self._shown(conn, task.id)
            conn.execute(
                "UPDATE tasks SET after_tickets = ?, updated_at = ? WHERE id = ?",
                (value, to_db_timestamp(now), task.id),
            )
            self._event(
                conn, task.id, now, actor, FIELD_AFTER_TICKETS,
                AFTER_TITLES[task.after_tickets], AFTER_TITLES[value],
            )  # fmt: skip
            self._progress_moved(conn, task.id, before, now, actor)

    def ticket_items(self, task_id: int | None = None) -> list[TicketItem]:
        """An Tickets gebundene Punkte nicht erledigter Aufgaben; mit ``task_id`` nur die einer
        Aufgabe. Erledigte Aufgaben gleicht das Portal nicht mehr ab."""
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT c.task_id, c.id, c.ticket, c.done FROM task_checklist c"
                " JOIN tasks t ON t.id = c.task_id"
                " WHERE c.ticket IS NOT NULL AND t.status <> 'erledigt'"
                " AND (? IS NULL OR c.task_id = ?) ORDER BY c.id",
                (task_id, task_id),
            ).fetchall()
        return [TicketItem(r["task_id"], r["id"], r["ticket"], bool(r["done"])) for r in rows]

    def sync_ticket_items(
        self,
        closed: Mapping[int, bool],
        *,
        now: datetime,
        task_id: int | None = None,
        today: date | None = None,
    ) -> list[int]:
        """Gebundene Punkte an den Zustand ihrer Tickets angleichen: ``closed`` sagt je
        Ticket-Nummer, ob es erledigt oder geschlossen ist; Nummern, die fehlen, bleiben, wie
        sie sind. Ein wieder geöffnetes Ticket nimmt den Haken zurück.

        Hakt ein Ticket den letzten offenen Punkt ab, gilt ``after_tickets`` der Aufgabe:
        ``erledigt`` setzt den Status (mit Folgeaufgabe, falls sie wiederkehrt), ``pruefung``
        lässt sie offen bei 90 %. Beides vermerkt ein Kommentar des Portals. Liefert die
        Nummern der geänderten Aufgaben."""
        changed: list[int] = []
        finished: list[int] = []
        by_task: dict[int, list[TicketItem]] = {}
        for item in self.ticket_items(task_id):
            wanted = closed.get(item.number)
            if wanted is not None and wanted != item.done:
                by_task.setdefault(item.task_id, []).append(item)
        for found_id, items in by_task.items():
            with self._db.transaction() as conn:
                row = conn.execute(_SELECT + " WHERE t.id = ?", (found_id,)).fetchone()
                if row is None or row["status"] == STATUS_DONE:
                    continue
                task = _task(row)
                before = self._shown(conn, found_id)
                checked: list[int] = []
                for item in items:
                    cursor = conn.execute(
                        "UPDATE task_checklist SET done = ?"
                        " WHERE id = ? AND ticket = ? AND done = ?",
                        (0 if item.done else 1, item.item_id, item.number, 1 if item.done else 0),
                    )
                    if cursor.rowcount and not item.done:
                        checked.append(item.number)
                self._touch(conn, found_id, now)
                self._progress_moved(conn, found_id, before, now, PORTAL_AUTHOR)
                changed.append(found_id)
                open_left = conn.execute(
                    "SELECT COUNT(*) FROM task_checklist WHERE task_id = ? AND done = 0",
                    (found_id,),
                ).fetchone()[0]
                if not checked or open_left or task.after_tickets == AFTER_NOTHING:
                    continue
                numbers = ", ".join(f"#{number}" for number in sorted(checked))
                if task.after_tickets == AFTER_DONE:
                    self._status(conn, task, STATUS_DONE, "", PORTAL_AUTHOR, now)
                    self._recur(conn, found_id, PORTAL_AUTHOR, now, None, today)
                    finished.append(found_id)
                    note = f"Ticket {numbers} erledigt: Aufgabe automatisch erledigt"
                else:
                    note = (
                        f"Ticket {numbers} erledigt: Aufgabe zur Prüfung, Fortschritt"
                        f" {REVIEW_PERCENT} %. Bitte prüfen und erledigen."
                    )
                conn.execute(
                    "INSERT INTO task_comments (task_id, author_id, author_name, text, created_at)"
                    " VALUES (?, NULL, ?, ?, ?)",
                    (found_id, PORTAL_AUTHOR, note, to_db_timestamp(now)),
                )
        for found_id in finished:
            self.release(found_id, now=now)
        return changed

    def note_ticket(self, task_id: int, number: int, *, actor: str, by: str, now: datetime) -> bool:
        """Ein Ticket wurde aus der Aufgabe heraus angelegt: Kommentar des Portals und Verlauf.

        ``by`` ist der Name zur Anzeige, ``actor`` der Benutzername für den Verlauf. False, wenn
        es die Aufgabe nicht mehr gibt. Der Kommentar zählt nicht gegen die Obergrenze."""
        with self._db.transaction() as conn:
            if conn.execute("SELECT 1 FROM tasks WHERE id = ?", (task_id,)).fetchone() is None:
                return False
            conn.execute(
                "INSERT INTO task_comments (task_id, author_id, author_name, text, created_at)"
                " VALUES (?, NULL, ?, ?, ?)",
                (
                    task_id,
                    PORTAL_AUTHOR,
                    f"Ticket {number} angelegt von {by}",
                    to_db_timestamp(now),
                ),
            )
            self._event(conn, task_id, now, actor, FIELD_TICKET, "", str(number))
            self._touch(conn, task_id, now)
        return True

    def noted_tickets(self, task_id: int) -> list[NotedTicket]:
        """Von Hand vermerkte Tickets, jüngstes zuerst."""
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT number, added_at, added_by FROM task_tickets WHERE task_id = ?"
                " ORDER BY added_at DESC, number DESC",
                (task_id,),
            ).fetchall()
        return [
            NotedTicket(r["number"], from_db_timestamp(r["added_at"]), r["added_by"]) for r in rows
        ]

    def add_noted_ticket(
        self, task_id: int, number: int, *, actor: str, by: str, now: datetime
    ) -> bool:
        """Ein Ticket von Hand vermerken; False, wenn die Nummer dort schon steht.

        ``by`` ist der Name zur Anzeige, ``actor`` der Benutzername für den Verlauf."""
        with self._db.transaction() as conn:
            numbers = [
                row["number"]
                for row in conn.execute(
                    "SELECT number FROM task_tickets WHERE task_id = ?", (task_id,)
                )
            ]
            if number in numbers:
                return False
            if len(numbers) >= MAX_TICKETS:
                raise LimitError(f"Höchstens {MAX_TICKETS} vermerkte Tickets je Aufgabe.")
            conn.execute(
                "INSERT INTO task_tickets (task_id, number, added_at, added_by)"
                " VALUES (?, ?, ?, ?)",
                (task_id, number, to_db_timestamp(now), by),
            )
            self._event(conn, task_id, now, actor, FIELD_TICKET_NOTED, "", str(number))
            self._touch(conn, task_id, now)
        return True

    def remove_noted_ticket(self, task_id: int, number: int, *, actor: str, now: datetime) -> bool:
        """Den Vermerk entfernen; False, wenn es ihn nicht gab. Das Ticket selbst bleibt."""
        with self._db.transaction() as conn:
            cursor = conn.execute(
                "DELETE FROM task_tickets WHERE task_id = ? AND number = ?", (task_id, number)
            )
            if cursor.rowcount == 0:
                return False
            # Seit 3.59.0: Der Punkt der Checkliste zu diesem Ticket geht mit.
            before = self._shown(conn, task_id)
            conn.execute(
                "DELETE FROM task_checklist WHERE task_id = ? AND ticket = ?", (task_id, number)
            )
            self._progress_moved(conn, task_id, before, now, actor)
            self._event(conn, task_id, now, actor, FIELD_TICKET_REMOVED, str(number), "")
            self._touch(conn, task_id, now)
        return True
