"""Hilfe für Tests, die mehr als die eine mitgelieferte Checkliste brauchen."""

from __future__ import annotations

from infraportal.db import Database


def use_two_lists(database: Database) -> None:
    """Ersetzt die Beispielliste durch zwei leere mit den Schlüsseln hr und fi."""
    with database.transaction() as conn:
        conn.execute("DELETE FROM sap_package_items")
        conn.execute("DELETE FROM sap_package_lists")
        conn.execute(
            "INSERT INTO sap_package_lists (key, name, position) VALUES"
            " ('hr', 'SAP HR Support Packages', 1), ('fi', 'SAP FI Support Packages', 2)"
        )
