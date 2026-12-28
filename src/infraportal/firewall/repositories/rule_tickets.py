"""Tickets zu Firewall-Regeln, bevor und nachdem sie in Azure DevOps angelegt sind.

Teil der Klasse ``Repository`` (``firewall/repository.py``).
"""

from __future__ import annotations

import json
from collections.abc import Iterable

from ...db import Database, to_db_timestamp, utc_now
from ..models import PendingTicket
from ._rows import _row_to_pending


class RuleTicketsMixin:
    """Datenzugriff auf Regel-Tickets; ``_db`` setzt ``Repository``."""

    _db: Database

    def add_rule_ticket(
        self,
        server_id: int,
        payload: dict,
        rule_ids: Iterable[int],
        created_by_id: int | None,
    ) -> PendingTicket:
        """Hält den Inhalt eines Tickets fest; angelegt wird es danach in Azure DevOps."""
        now = utc_now()
        with self._db.transaction() as conn:
            cursor = conn.execute(
                "INSERT INTO firewall_tickets (server_id, payload_json, created_by, created_at)"
                " VALUES (?, ?, ?, ?)",
                (server_id, json.dumps(payload), created_by_id, to_db_timestamp(now)),
            )
            ticket_id = cursor.lastrowid or 0
            conn.executemany(
                "INSERT INTO firewall_rule_tickets (rule_id, ticket_id) VALUES (?, ?)",
                [(rule_id, ticket_id) for rule_id in rule_ids],
            )
        return PendingTicket(ticket_id, server_id, payload, now)

    def count_pending_tickets(self) -> int:
        with self._db.connect() as conn:
            return conn.execute(
                "SELECT COUNT(*) FROM firewall_tickets WHERE work_item_id IS NULL"
            ).fetchone()[0]

    def pending_rule_tickets(self, server_id: int) -> list[PendingTicket]:
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM firewall_tickets WHERE server_id = ? AND work_item_id IS NULL"
                " ORDER BY id",
                (server_id,),
            ).fetchall()
        return [_row_to_pending(row) for row in rows]

    def pending_ticket_for_rule(self, server_id: int, rule_id: int) -> PendingTicket | None:
        """Das älteste Ticket der Regel, das noch nicht in Azure DevOps steht (seit 2.7.0)."""
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT t.* FROM firewall_tickets t"
                " JOIN firewall_rule_tickets rt ON rt.ticket_id = t.id"
                " WHERE t.server_id = ? AND rt.rule_id = ? AND t.work_item_id IS NULL"
                " ORDER BY t.id LIMIT 1",
                (server_id, rule_id),
            ).fetchone()
        return _row_to_pending(row) if row else None

    def get_pending_ticket(self, server_id: int, ticket_id: int) -> PendingTicket | None:
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM firewall_tickets"
                " WHERE id = ? AND server_id = ? AND work_item_id IS NULL",
                (ticket_id, server_id),
            ).fetchone()
        return _row_to_pending(row) if row else None

    def complete_rule_ticket(self, ticket_id: int, work_item_id: int) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE firewall_tickets SET work_item_id = ? WHERE id = ?",
                (work_item_id, ticket_id),
            )

    def discard_rule_ticket(self, server_id: int, ticket_id: int) -> bool:
        with self._db.transaction() as conn:
            cursor = conn.execute(
                "DELETE FROM firewall_tickets"
                " WHERE id = ? AND server_id = ? AND work_item_id IS NULL",
                (ticket_id, server_id),
            )
        return cursor.rowcount == 1
