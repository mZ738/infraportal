"""Vorlagen der Anwendung Aufgaben (seit 3.63.0, docs/aufgaben.md „Vorlagen“).

Zwei Arten, beide je Sachgebiet (``team``; die Einschränkung nach Sachgebiet filtert sie wie
Aufgaben):

* **Checklisten-Vorlage** (``task_checklist_templates``): ein Name und Punkte in fester
  Reihenfolge. Sie lässt sich an einer Aufgabe einfügen.
* **Aufgabenvorlage** (``task_templates``): was „Aufgabe anlegen“ vorbelegt: Titel,
  Beschreibung, Priorität, Mandant, Wiederholung und „fällig in N Tagen“. Personen und feste
  Termine trägt sie nicht. Sie kann auf eine Checklisten-Vorlage desselben Sachgebiets
  verweisen; deren Punkte kommen beim Anlegen mit. Punkte stehen damit an einer Stelle.

Eine Vorlage ist eine Kopiervorlage: Aufgaben, die aus ihr entstanden sind, ändern sich nicht,
wenn die Vorlage sich ändert oder gelöscht wird.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from ..db import Database, from_db_timestamp, inserted_id, to_db_timestamp
from ..team_term import TERM
from .models import PRIORITY_NORMAL
from .recurrence import recurrence_title, sets_day

MAX_NAME = 100
MAX_DUE_DAYS = 3650
MAX_PRESETS = 200
"""So viele Vorlagen je Art und Sachgebiet."""


class DuplicateNameError(ValueError):
    """Im Sachgebiet gibt es schon eine Vorlage dieser Art mit dem Namen."""


class PresetLimitError(ValueError):
    """Das Sachgebiet hat schon die größte erlaubte Zahl an Vorlagen dieser Art."""


@dataclass(frozen=True)
class ChecklistPreset:
    id: int
    team: str
    name: str
    items: tuple[str, ...]
    updated_at: datetime
    used_by: int
    """So viele Aufgabenvorlagen verweisen auf diese Checkliste."""


@dataclass(frozen=True)
class TaskPreset:
    id: int
    team: str
    name: str
    title: str
    description: str
    priority: str
    tenants: str
    recurrence: str
    due_days: int | None
    checklist_id: int | None
    checklist_name: str
    checklist_items: int
    updated_at: datetime

    @property
    def due_from_rule(self) -> bool:
        """Ohne „fällig in N Tagen“ bestimmt der Takt die erste Fälligkeit."""
        return self.due_days is None and sets_day(self.recurrence)

    @property
    def recurrence_title(self) -> str:
        return recurrence_title(self.recurrence)


@dataclass(frozen=True)
class TaskPresetInput:
    team: str
    name: str
    title: str = ""
    description: str = ""
    priority: str = PRIORITY_NORMAL
    tenants: str = ""
    recurrence: str = ""
    due_days: int | None = None
    checklist_id: int | None = None


_TASK_SELECT = (
    "SELECT t.id, t.team, t.name, t.title, t.description, t.priority, t.tenants, t.recurrence,"
    " t.due_days, c.id AS checklist_id, COALESCE(c.name, '') AS checklist_name,"
    " (SELECT COUNT(*) FROM task_checklist_template_items i WHERE i.template_id = c.id)"
    " AS checklist_items, t.updated_at"
    " FROM task_templates t LEFT JOIN task_checklist_templates c ON c.id = t.checklist_id"
)


def _task_preset(row: sqlite3.Row) -> TaskPreset:
    return TaskPreset(
        id=row["id"],
        team=row["team"],
        name=row["name"],
        title=row["title"],
        description=row["description"],
        priority=row["priority"],
        tenants=row["tenants"],
        recurrence=row["recurrence"],
        due_days=row["due_days"],
        checklist_id=row["checklist_id"],
        checklist_name=row["checklist_name"],
        checklist_items=row["checklist_items"],
        updated_at=from_db_timestamp(row["updated_at"]),
    )


class PresetRepository:
    def __init__(self, database: Database) -> None:
        self._db = database

    # --- Checklisten-Vorlagen --------------------------------------------------------------

    def _checklists(
        self, conn: sqlite3.Connection, where: str, args: Sequence[object]
    ) -> list[ChecklistPreset]:
        # ``where`` ist ein fester Text dieses Moduls, Werte nur über ``args``.
        rows = conn.execute(
            "SELECT c.id, c.team, c.name, c.updated_at,"  # noqa: S608
            " (SELECT COUNT(*) FROM task_templates t WHERE t.checklist_id = c.id) AS used_by"
            f" FROM task_checklist_templates c {where}"
            " ORDER BY c.team COLLATE NOCASE, c.name COLLATE NOCASE",
            tuple(args),
        ).fetchall()
        items: dict[int, list[str]] = {row["id"]: [] for row in rows}
        for item in conn.execute(
            "SELECT template_id, text FROM task_checklist_template_items"
            " ORDER BY template_id, position, id"
        ):
            if item["template_id"] in items:
                items[item["template_id"]].append(item["text"])
        return [
            ChecklistPreset(
                id=row["id"],
                team=row["team"],
                name=row["name"],
                items=tuple(items[row["id"]]),
                updated_at=from_db_timestamp(row["updated_at"]),
                used_by=row["used_by"],
            )
            for row in rows
        ]

    def checklists(self, team: str = "") -> list[ChecklistPreset]:
        """Alle sichtbaren Checklisten-Vorlagen, mit ``team`` nur die des Sachgebiets."""
        with self._db.connect() as conn:
            if team:
                return self._checklists(conn, "WHERE c.team = ? COLLATE NOCASE", (team,))
            return self._checklists(conn, "", ())

    def checklist(self, preset_id: int) -> ChecklistPreset | None:
        with self._db.connect() as conn:
            found = self._checklists(conn, "WHERE c.id = ?", (preset_id,))
        return found[0] if found else None

    def save_checklist(
        self,
        preset_id: int | None,
        *,
        team: str,
        name: str,
        items: Sequence[str],
        actor: str,
        now: datetime,
    ) -> int:
        """Anlegen (``preset_id`` None) oder ändern; die Punkte ersetzen die bisherigen."""
        stamp = to_db_timestamp(now)
        with self._db.transaction() as conn:
            self._check_name(conn, "task_checklist_templates", team, name, preset_id)
            if preset_id is None:
                return self._insert_checklist(conn, team, name, items, actor, stamp)
            # Wechselt das Sachgebiet, passt die Checkliste nicht mehr zu Aufgabenvorlagen
            # des alten: Deren Verweis fällt weg.
            conn.execute(
                "UPDATE task_templates SET checklist_id = NULL, updated_at = ?"
                " WHERE checklist_id = ? AND team <> ? COLLATE NOCASE",
                (stamp, preset_id, team),
            )
            conn.execute(
                "UPDATE task_checklist_templates SET team = ?, name = ?, updated_at = ?"
                " WHERE id = ?",
                (team, name, stamp, preset_id),
            )
            conn.execute(
                "DELETE FROM task_checklist_template_items WHERE template_id = ?",
                (preset_id,),
            )
            conn.executemany(
                "INSERT INTO task_checklist_template_items (template_id, position, text)"
                " VALUES (?, ?, ?)",
                [(preset_id, position, text) for position, text in enumerate(items, start=1)],
            )
        return preset_id

    def _insert_checklist(
        self,
        conn: sqlite3.Connection,
        team: str,
        name: str,
        items: Sequence[str],
        actor: str,
        stamp: str,
    ) -> int:
        self._check_room(conn, "task_checklist_templates", team)
        cursor = conn.execute(
            "INSERT INTO task_checklist_templates (team, name, created_by, created_at,"
            " updated_at) VALUES (?, ?, ?, ?, ?)",
            (team, name, actor, stamp, stamp),
        )
        preset_id = inserted_id(cursor)
        conn.executemany(
            "INSERT INTO task_checklist_template_items (template_id, position, text)"
            " VALUES (?, ?, ?)",
            [(preset_id, position, text) for position, text in enumerate(items, start=1)],
        )
        return preset_id

    def delete_checklist(self, preset_id: int) -> None:
        with self._db.transaction() as conn:
            conn.execute("DELETE FROM task_checklist_templates WHERE id = ?", (preset_id,))

    # --- Aufgabenvorlagen ------------------------------------------------------------------

    def tasks(self, team: str = "") -> list[TaskPreset]:
        """Alle sichtbaren Aufgabenvorlagen, mit ``team`` nur die des Sachgebiets."""
        order = " ORDER BY t.team COLLATE NOCASE, t.name COLLATE NOCASE"
        with self._db.connect() as conn:
            if team:
                rows = conn.execute(
                    _TASK_SELECT + " WHERE t.team = ? COLLATE NOCASE" + order, (team,)
                ).fetchall()
            else:
                rows = conn.execute(_TASK_SELECT + order).fetchall()
        return [_task_preset(row) for row in rows]

    def task(self, preset_id: int) -> TaskPreset | None:
        with self._db.connect() as conn:
            row = conn.execute(_TASK_SELECT + " WHERE t.id = ?", (preset_id,)).fetchone()
        return _task_preset(row) if row is not None else None

    def save_task(
        self, preset_id: int | None, data: TaskPresetInput, *, actor: str, now: datetime
    ) -> int:
        stamp = to_db_timestamp(now)
        with self._db.transaction() as conn:
            self._check_name(conn, "task_templates", data.team, data.name, preset_id)
            if preset_id is None:
                return self._insert_task(conn, data, data.checklist_id, actor, stamp)
            conn.execute(
                "UPDATE task_templates SET team = ?, name = ?, title = ?, description = ?,"
                " priority = ?, tenants = ?, recurrence = ?, due_days = ?, checklist_id = ?,"
                " updated_at = ? WHERE id = ?",
                (*self._values(data, data.checklist_id), stamp, preset_id),
            )
        return preset_id

    def save_from_task(
        self, data: TaskPresetInput, items: Sequence[str], *, actor: str, now: datetime
    ) -> int:
        """„Als Vorlage speichern“ an einer Aufgabe: die Aufgabenvorlage und, wenn die Aufgabe
        Punkte hat, eine Checklisten-Vorlage gleichen Namens, auf die sie verweist. Beides
        oder nichts."""
        stamp = to_db_timestamp(now)
        with self._db.transaction() as conn:
            self._check_name(conn, "task_templates", data.team, data.name, None)
            checklist_id = None
            if items:
                self._check_name(conn, "task_checklist_templates", data.team, data.name, None)
                checklist_id = self._insert_checklist(
                    conn, data.team, data.name, items, actor, stamp
                )
            return self._insert_task(conn, data, checklist_id, actor, stamp)

    @staticmethod
    def _values(data: TaskPresetInput, checklist_id: int | None) -> tuple[object, ...]:
        return (
            data.team,
            data.name,
            data.title,
            data.description,
            data.priority,
            data.tenants,
            data.recurrence,
            data.due_days,
            checklist_id,
        )

    def _insert_task(
        self,
        conn: sqlite3.Connection,
        data: TaskPresetInput,
        checklist_id: int | None,
        actor: str,
        stamp: str,
    ) -> int:
        self._check_room(conn, "task_templates", data.team)
        cursor = conn.execute(
            "INSERT INTO task_templates (team, name, title, description, priority,"
            " tenants, recurrence, due_days, checklist_id, created_by, created_at,"
            " updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (*self._values(data, checklist_id), actor, stamp, stamp),
        )
        return inserted_id(cursor)

    def delete_task(self, preset_id: int) -> None:
        with self._db.transaction() as conn:
            conn.execute("DELETE FROM task_templates WHERE id = ?", (preset_id,))

    # --- gemeinsam -------------------------------------------------------------------------

    @staticmethod
    def _check_name(
        conn: sqlite3.Connection, table: str, team: str, name: str, own: int | None
    ) -> None:
        # ``table`` ist einer der beiden festen Namen dieses Moduls.
        row = conn.execute(
            f"SELECT id FROM {table}"  # noqa: S608
            " WHERE team = ? COLLATE NOCASE AND name = ? COLLATE NOCASE",
            (team, name),
        ).fetchone()
        if row is not None and row[0] != own:
            raise DuplicateNameError(f"Im {TERM.one} {team} gibt es schon eine Vorlage „{name}“.")

    @staticmethod
    def _check_room(conn: sqlite3.Connection, table: str, team: str) -> None:
        count = conn.execute(
            f"SELECT COUNT(*) FROM {table} WHERE team = ? COLLATE NOCASE",  # noqa: S608
            (team,),
        ).fetchone()[0]
        if count >= MAX_PRESETS:
            raise PresetLimitError(f"Höchstens {MAX_PRESETS} Vorlagen dieser Art je {TERM.one}.")
