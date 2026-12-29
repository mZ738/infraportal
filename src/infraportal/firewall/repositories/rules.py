"""Firewall-Regeln eines Servers: lesen, gemeinsam speichern, löschen.

Teil der Klasse ``Repository`` (``firewall/repository.py``).
"""

from __future__ import annotations

import sqlite3

from ...db import Database, to_db_timestamp, utc_now
from ...repository import User
from ..models import (
    AddressNotFoundError,
    DuplicateRuleError,
    IpVersionConflictError,
    RuleChangedError,
    RuleEdit,
    RuleRecord,
    RuleRowError,
    SavedRule,
)
from ..validation import ValidRule
from ._rows import (
    _RULE_ORDER,
    _RULE_SELECT,
    _ensure_rule_fits_server,
    _is_unique_violation,
    _row_to_rule,
)


class RulesMixin:
    """Datenzugriff auf Firewall-Regeln; ``_db`` setzt ``Repository``."""

    _db: Database

    def list_rules(self, server_id: int) -> list[RuleRecord]:
        with self._db.connect() as conn:
            rows = conn.execute(
                _RULE_SELECT + " WHERE r.server_id = ?" + _RULE_ORDER, (server_id,)
            ).fetchall()
        return [_row_to_rule(row) for row in rows]

    def get_rule(self, server_id: int, rule_id: int) -> RuleRecord | None:
        """Nur Regeln des angegebenen Servers (verhindert Zugriff über fremde Server-URLs)."""
        with self._db.connect() as conn:
            row = conn.execute(
                _RULE_SELECT + " WHERE r.id = ? AND r.server_id = ?", (rule_id, server_id)
            ).fetchone()
        return _row_to_rule(row) if row else None

    def add_rule(self, server_id: int, rule: ValidRule, created_by: User) -> int:
        """Eine neue Regel, über denselben Weg wie das Popup (``save_rules``).

        Bis 3.70.1 hatte diese Methode ein eigenes INSERT, das nur die Tests nutzten; die
        Oberfläche speichert über ``save_rules``. Seit 3.70.2 prüfen die Tests damit den echten
        Weg. Die Fehler sind dieselben wie vorher.
        """
        [saved] = self._save_one(server_id, RuleEdit(rule=rule), created_by)
        return saved.after.id

    def update_rule(self, server_id: int, rule_id: int, rule: ValidRule) -> bool:
        """Eine Regel ändern, über ``save_rules``; ``False``, wenn sie nicht zu dem Server
        gehört."""
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT updated_at, created_by FROM firewall_rules WHERE id = ? AND server_id = ?",
                (rule_id, server_id),
            ).fetchone()
        if row is None:
            return False
        edit = RuleEdit(rule=rule, rule_id=rule_id, stamp=row["updated_at"])
        self._save_one(server_id, edit, None)
        return True

    def _save_one(self, server_id: int, edit: RuleEdit, created_by: User | None) -> list[SavedRule]:
        try:
            return self.save_rules(server_id, [edit], created_by)
        except RuleRowError as exc:
            cause = exc.__cause__
            if isinstance(cause, IpVersionConflictError | AddressNotFoundError):
                raise cause from None
            if isinstance(cause, sqlite3.IntegrityError):
                raise DuplicateRuleError from cause
            raise

    def save_rules(
        self, server_id: int, edits: list[RuleEdit], created_by: User | None
    ) -> list[SavedRule]:
        """Speichert alle Zeilen des Popups gemeinsam: alles oder nichts. Liefert nur, was sich
        geändert hat. Eine Regel, die seit dem Öffnen geändert wurde, bricht alles ab."""
        now = to_db_timestamp(utc_now())
        saved: list[tuple[RuleRecord | None, int]] = []
        with self._db.transaction() as conn:
            for index, edit in enumerate(edits):
                rule = edit.rule
                values = (
                    rule.server_role.value,
                    rule.peer,
                    rule.protocol.value,
                    rule.ports,
                    rule.port_first,
                    rule.description,
                    rule.tenants,
                    rule.ticket_reference,
                    rule.form_url,
                )
                try:
                    address_id = _ensure_rule_fits_server(
                        conn, server_id, rule.peer, rule.address_id
                    )
                    if edit.rule_id is None:
                        cursor = conn.execute(
                            "INSERT INTO firewall_rules (server_role, peer, protocol, ports,"
                            " port_first, description, tenants, ticket_reference, form_url,"
                            " address_id, server_id, created_by, created_at, updated_at)"
                            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                            (
                                *values,
                                address_id,
                                server_id,
                                created_by.id if created_by else None,
                                now,
                                now,
                            ),
                        )
                        saved.append((None, cursor.lastrowid or 0))
                        continue
                    row = conn.execute(
                        _RULE_SELECT + " WHERE r.id = ? AND r.server_id = ?",
                        (edit.rule_id, server_id),
                    ).fetchone()
                    if row is None or row["updated_at"] != edit.stamp:
                        raise RuleChangedError
                    before = _row_to_rule(row)
                    if (
                        before.address_id,
                        before.server_role,
                        before.peer,
                        before.protocol,
                        before.ports,
                        before.port_first,
                        before.description,
                        before.tenants,
                        before.ticket_reference,
                        before.form_url,
                    ) == (
                        address_id,
                        rule.server_role,
                        rule.peer,
                        rule.protocol,
                        rule.ports,
                        rule.port_first,
                        rule.description,
                        rule.tenants,
                        rule.ticket_reference,
                        rule.form_url,
                    ):
                        continue
                    conn.execute(
                        "UPDATE firewall_rules SET server_role = ?, peer = ?, protocol = ?,"
                        " ports = ?, port_first = ?, description = ?, tenants = ?,"
                        " ticket_reference = ?, form_url = ?, address_id = ?, updated_at = ?"
                        " WHERE id = ?",
                        (*values, address_id, now, edit.rule_id),
                    )
                    saved.append((before, edit.rule_id))
                except sqlite3.IntegrityError as exc:
                    if _is_unique_violation(exc):
                        raise RuleRowError(index, str(DuplicateRuleError()), "ports") from exc
                    raise
                except IpVersionConflictError as exc:
                    raise RuleRowError(index, str(exc), "peer") from exc
                except AddressNotFoundError as exc:
                    raise RuleRowError(index, str(exc), "address") from exc
                except RuleChangedError as exc:
                    raise RuleRowError(index, str(exc)) from exc
            result = []
            for before, rule_id in saved:
                row = conn.execute(_RULE_SELECT + " WHERE r.id = ?", (rule_id,)).fetchone()
                result.append(SavedRule(before=before, after=_row_to_rule(row)))
        return result

    def delete_rules(self, server_id: int) -> int:
        """Alle Regeln eines Servers; seine Stammdaten bleiben. Liefert ihre Zahl."""
        with self._db.transaction() as conn:
            cursor = conn.execute("DELETE FROM firewall_rules WHERE server_id = ?", (server_id,))
        return cursor.rowcount

    def delete_rule(self, server_id: int, rule_id: int) -> bool:
        with self._db.transaction() as conn:
            cursor = conn.execute(
                "DELETE FROM firewall_rules WHERE id = ? AND server_id = ?", (rule_id, server_id)
            )
        return cursor.rowcount == 1
