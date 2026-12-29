"""Datenzugriff der Anwendung „SAP Package Bereitstellung“."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Collection, Mapping, Sequence
from datetime import date

from ..config import SAPPACKAGES_APP
from ..db import Database, inserted_id, to_db_timestamp, utc_now
from ..repository import ROLE_ADMIN, ROLE_USER, ROLE_VIEWER
from .copying import Plan, plan
from .models import NO_SYSTEM, STATUS_OPEN, Item, ItemData, Person

_SELECT = (
    "SELECT i.*, COALESCE(NULLIF(u.display_name, ''), u.username, '') AS assignee_name"
    " FROM sap_package_items i LEFT JOIN users u ON u.id = i.assignee_id"
)
_FIELDS = (
    "checklist, title, description, tenants, assignee_id, due_on, status, ticket_id, task_id,"
    " system"
)


def _item(row: sqlite3.Row) -> Item:
    return Item(
        id=row["id"],
        checklist=row["checklist"],
        title=row["title"],
        description=row["description"],
        tenants=row["tenants"],
        assignee_id=row["assignee_id"],
        assignee_name=row["assignee_name"],
        due_on=date.fromisoformat(row["due_on"]) if row["due_on"] else None,
        status=row["status"],
        ticket_id=row["ticket_id"],
        task_id=row["task_id"],
        system=row["system"],
    )


def _values(data: ItemData) -> tuple[object, ...]:
    return (
        data.checklist,
        data.title,
        data.description,
        data.tenants,
        data.assignee_id,
        data.due_on.isoformat() if data.due_on else None,
        data.status,
        data.ticket_id,
        data.task_id,
        data.system,
    )


def _stored(system: str) -> str:
    return "" if system == NO_SYSTEM else system


def _insert(conn: sqlite3.Connection, data: ItemData, now: str) -> int:
    cursor = conn.execute(
        f"INSERT INTO sap_package_items ({_FIELDS}, created_at, updated_at)"  # noqa: S608
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (*_values(data), now, now),
    )
    return inserted_id(cursor)


def _plans(
    conn: sqlite3.Connection,
    items: Sequence[Item],
    targets: Sequence[str],
    people: Collection[int],
    tenants: bool,
) -> list[Plan]:
    found = []
    for system in targets:
        checklist = items[0].checklist if items else ""
        existing = conn.execute(
            "SELECT title FROM sap_package_items WHERE checklist = ? AND system = ? COLLATE NOCASE",
            (checklist, system),
        ).fetchall()
        titles = [row["title"] for row in existing]
        found.append(plan(items, system, titles, people, tenants=tenants))
    return found


class PackageRepository:
    def __init__(self, database: Database) -> None:
        self._db = database

    def lists(self) -> dict[str, str]:
        """Die Checklisten in ihrer Reihenfolge: Schlüssel → Name (seit 4.6.0)."""
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT key, name FROM sap_package_lists ORDER BY position, name COLLATE NOCASE"
            ).fetchall()
        return {row["key"]: row["name"] for row in rows}

    def list_counts(self) -> dict[str, int]:
        """Zahl der Punkte je Checkliste."""
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT checklist, COUNT(*) AS n FROM sap_package_items GROUP BY checklist"
            ).fetchall()
        return {row["checklist"]: row["n"] for row in rows}

    def save_lists(
        self, names: Mapping[str, str], added: Sequence[str], removed: Collection[str]
    ) -> None:
        """Speichert die Seite „Listen“: ``names`` = Schlüssel → Name in der neuen Reihenfolge,
        ``added`` = Namen neuer Listen (danach), ``removed`` = Schlüssel zu löschender Listen.

        Eine Liste mit Punkten wird nicht gelöscht (``ValueError``). Die Namen sind vorher
        geprüft; doppelte lehnt die Datenbank ab."""
        with self._db.transaction() as conn:
            for key in removed:
                used = conn.execute(
                    "SELECT COUNT(*) FROM sap_package_items WHERE checklist = ?", (key,)
                ).fetchone()[0]
                if used:
                    raise ValueError(key)
                conn.execute("DELETE FROM sap_package_lists WHERE key = ?", (key,))
            # Erst alle Namen frei machen: Sonst scheitert ein Tausch zweier Namen an UNIQUE.
            # Ein führendes Leerzeichen hat kein geprüfter Name.
            for key in names:
                conn.execute(
                    "UPDATE sap_package_lists SET name = ? WHERE key = ?", (f" {key}", key)
                )
            for position, (key, name) in enumerate(names.items(), start=1):
                conn.execute(
                    "UPDATE sap_package_lists SET name = ?, position = ? WHERE key = ?",
                    (name, position, key),
                )
            taken = {row[0] for row in conn.execute("SELECT key FROM sap_package_lists")}
            number = 1
            for offset, name in enumerate(added, start=len(names) + 1):
                while f"l{number}" in taken:
                    number += 1
                taken.add(f"l{number}")
                conn.execute(
                    "INSERT INTO sap_package_lists (key, name, position) VALUES (?, ?, ?)",
                    (f"l{number}", name, offset),
                )

    def items(self, checklist: str, system: str, *, descending: bool = False) -> list[Item]:
        """Punkte einer Liste für ein System (``NO_SYSTEM`` = ohne) nach Fälligkeit; ohne Datum
        in beiden Richtungen am Ende."""
        order = "DESC" if descending else "ASC"
        with self._db.connect() as conn:
            rows = conn.execute(
                f"{_SELECT} WHERE i.checklist = ? AND i.system = ? COLLATE NOCASE"
                f" ORDER BY i.due_on IS NULL, i.due_on {order}, i.id",
                (checklist, _stored(system)),
            ).fetchall()
        return [_item(row) for row in rows]

    def without_system(self) -> bool:
        """Gibt es noch Punkte ohne System (angelegt vor 4.4.0)?"""
        with self._db.connect() as conn:
            found = conn.execute("SELECT 1 FROM sap_package_items WHERE system = '' LIMIT 1")
            return found.fetchone() is not None

    def assignments(self) -> dict[str, str]:
        """Checkliste je System, Schlüssel in ``casefold``; fehlt ein System, gilt es für alle
        (seit 4.5.0)."""
        with self._db.connect() as conn:
            rows = conn.execute("SELECT name, checklist FROM sap_package_systems").fetchall()
        return {row["name"].casefold(): row["checklist"] for row in rows}

    def counts(self) -> dict[str, dict[str, int]]:
        """Zahl der Punkte je System (``casefold``) und Checkliste."""
        found: dict[str, dict[str, int]] = {}
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT system, checklist, COUNT(*) AS n FROM sap_package_items"
                " WHERE system != '' GROUP BY system, checklist"
            ).fetchall()
        for row in rows:
            per_list = found.setdefault(row["system"].casefold(), {})
            per_list[row["checklist"]] = per_list.get(row["checklist"], 0) + row["n"]
        return found

    def assign(self, changes: Mapping[str, str]) -> None:
        """Setzt die Checkliste je System; leer nimmt die Zuweisung heraus.

        Vergleich in Python: SQLite kennt NOCASE nur für ASCII."""
        with self._db.transaction() as conn:
            rows = conn.execute("SELECT id, name FROM sap_package_systems").fetchall()
            ids = {row["name"].casefold(): row["id"] for row in rows}
            for name, checklist in changes.items():
                row_id = ids.get(name.casefold())
                if row_id is not None:
                    conn.execute("DELETE FROM sap_package_systems WHERE id = ?", (row_id,))
                if checklist:
                    conn.execute(
                        "INSERT INTO sap_package_systems (name, checklist) VALUES (?, ?)",
                        (name, checklist),
                    )

    def get(self, item_id: int) -> Item | None:
        with self._db.connect() as conn:
            row = conn.execute(f"{_SELECT} WHERE i.id = ?", (item_id,)).fetchone()
        return _item(row) if row else None

    def people(self) -> list[Person]:
        """Wählbar: nicht gesperrt und Admin oder mit einer Rolle in dieser Anwendung."""
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT u.id, COALESCE(NULLIF(u.display_name, ''), u.username) AS label"
                " FROM users u LEFT JOIN user_app_roles r ON r.user_id = u.id AND r.app = ?"
                " WHERE u.disabled_at IS NULL AND (u.role = ? OR r.role IN (?, ?))"
                " ORDER BY label COLLATE NOCASE",
                (SAPPACKAGES_APP, ROLE_ADMIN, ROLE_USER, ROLE_VIEWER),
            ).fetchall()
        return [Person(row["id"], row["label"]) for row in rows]

    def create(self, data: ItemData) -> int:
        with self._db.transaction() as conn:
            return _insert(conn, data, to_db_timestamp(utc_now()))

    def copy_plans(
        self, items: Sequence[Item], targets: Sequence[str], *, tenants: bool = False
    ) -> list[Plan]:
        """Vorschau: was jedes Zielsystem bekäme."""
        people = {person.id for person in self.people()}
        with self._db.connect() as conn:
            return _plans(conn, items, targets, people, tenants)

    def copy(self, items: Sequence[Item], targets: Sequence[str], *, tenants: bool = False) -> int:
        """Legt die Punkte an den Zielsystemen an und liefert ihre Zahl.

        Was es am Ziel schon gibt, prüft dieselbe Transaktion: Ein doppelt abgeschicktes Formular
        legt nichts doppelt an. Reihenfolge der Quelle, weil Punkte ohne Datum nach ihrer Nummer
        stehen."""
        people = {person.id for person in self.people()}
        now = to_db_timestamp(utc_now())
        with self._db.transaction() as conn:
            new = [data for p in _plans(conn, items, targets, people, tenants) for data in p.new]
            for data in new:
                _insert(conn, data, now)
        return len(new)

    def update(self, item_id: int, data: ItemData) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE sap_package_items SET checklist = ?, title = ?, description = ?,"
                " tenants = ?, assignee_id = ?, due_on = ?, status = ?, ticket_id = ?,"
                " task_id = ?, system = ?, updated_at = ? WHERE id = ?",
                (*_values(data), to_db_timestamp(utc_now()), item_id),
            )

    def set_status(self, item_id: int, status: str) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE sap_package_items SET status = ?, updated_at = ? WHERE id = ?",
                (status, to_db_timestamp(utc_now()), item_id),
            )

    def delete(self, item_id: int) -> None:
        with self._db.transaction() as conn:
            conn.execute("DELETE FROM sap_package_items WHERE id = ?", (item_id,))

    def reset(self, checklist: str, system: str, tenants: Sequence[str] = ()) -> int:
        """Neue Runde für ein System: alle Punkte offen, ohne Datum, Ticket und Aufgabe.

        Mit ``tenants`` bekommt jeder Punkt genau diese Mandanten, ohne bleiben seine.
        Verantwortliche und Beschreibung bleiben immer.

        Zurückgesetzt wird, was die Liste zeigt: Wer auf Sachgebiete eingeschränkt ist, sieht
        einen Punkt mit der Aufgabe eines fremden Sachgebiets nicht (teamscope), und der Punkt
        bleibt. Bis 4.11.0 brach das Zurücksetzen an ihm ab."""
        with self._db.connect() as conn:
            shown = conn.execute(
                "SELECT id FROM sap_package_items WHERE checklist = ? AND system = ?"
                " COLLATE NOCASE",
                (checklist, _stored(system)),
            ).fetchall()
        with self._db.transaction() as conn:
            cursor = conn.execute(
                "UPDATE sap_package_items SET status = ?, due_on = NULL, ticket_id = NULL,"
                " task_id = NULL, tenants = CASE WHEN ? THEN ? ELSE tenants END,"
                " updated_at = ? WHERE id IN (SELECT value FROM json_each(?))",
                (
                    STATUS_OPEN,
                    bool(tenants),
                    ", ".join(tenants),
                    to_db_timestamp(utc_now()),
                    json.dumps([row["id"] for row in shown]),
                ),
            )
        return cursor.rowcount
