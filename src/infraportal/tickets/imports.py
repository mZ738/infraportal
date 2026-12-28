"""Import von Arbeitselementen aus einer JSON-Datei (Spezialfunktionen, seit 4.2.0).

Die Datei steht nach dem Hochladen als Vorschau in der Datenbank; nach der Bestätigung legt ein
Thread die Elemente nacheinander an, Eltern vor Kindern. Beim ersten Fehler hält er an: Was
darunter hängt, hätte sonst kein Elternteil. „Fortsetzen“ macht an derselben Stelle weiter.

Ein Element wird vor dem Aufruf als ``sending`` vermerkt. Bricht die Verbindung ab oder endet das
Portal, weiß niemand, ob Azure DevOps es noch angelegt hat. Beim Fortsetzen sucht der Thread
deshalb unter dem Elternteil nach demselben Typ und Titel, bevor er ein zweites Mal anlegt.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime

from ..audit import AuditLog
from ..db import Database, from_db_timestamp, inserted_id, to_db_timestamp, utc_now
from ..devopstickets import FAILED, number_list
from ..integrations.azuredevops.client import AzureDevOpsError, WorkItemDraft
from .fields import known_fields
from .form import description_html
from .importfile import ImportFile, type_counts
from .tree import Node, TicketClient, parse_item

logger = logging.getLogger(__name__)

DRAFT, RUNNING, STOPPING, STOPPED, DONE = "draft", "running", "stopping", "stopped", "done"
STATE_TITLES = {
    DRAFT: "Vorschau",
    RUNNING: "läuft",
    STOPPING: "wird angehalten",
    STOPPED: "angehalten",
    DONE: "fertig",
}
INTERRUPTED = "Das Portal wurde währenddessen neu gestartet."
ON_REQUEST = "Auf Wunsch angehalten."
ACTION_CREATED = "Ticket-Import: Elemente anlegen"
"""Eintrag im Änderungsprotokoll am Ende eines Laufs, mit den Nummern der Elemente."""


@dataclass(frozen=True)
class TicketImport:
    id: int
    created_at: datetime
    user_id: int | None
    username: str
    file_name: str
    project: str
    parent_id: int
    parent_type: str
    parent_title: str
    area: str
    iteration: str
    tenants: tuple[str, ...]
    assigned_to: str
    due_on: date | None
    state: str
    message: str
    finished_at: datetime | None
    total: int = 0
    done: int = 0
    fields: dict[str, dict[str, str]] = field(default_factory=dict)
    """Weitere Felder je Typ (seit 4.4.0): Typ → Referenzname → Wert."""

    @property
    def state_title(self) -> str:
        return STATE_TITLES[self.state]

    @property
    def active(self) -> bool:
        return self.state in (RUNNING, STOPPING)


@dataclass(frozen=True)
class ImportItem:
    id: int
    parent_item_id: int | None
    depth: int
    type: str
    title: str
    description: str
    state: str
    work_item_id: int | None


class ImportRepository:
    def __init__(self, database: Database) -> None:
        self._db = database

    def add(self, source: ImportFile, parent: Node, file_name: str, user_id: int, who: str) -> int:
        """Neue Vorschau; eine ältere, nie gestartete derselben Person verschwindet."""
        with self._db.transaction() as conn:
            conn.execute(
                "DELETE FROM ticket_imports WHERE user_id = ? AND state = ?", (user_id, DRAFT)
            )
            cursor = conn.execute(
                "INSERT INTO ticket_imports (created_at, user_id, username, file_name, project,"
                " parent_id, parent_type, parent_title, area, iteration)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    to_db_timestamp(utc_now()),
                    user_id,
                    who,
                    file_name,
                    parent.project,
                    parent.id,
                    parent.type,
                    parent.title,
                    parent.area,
                    parent.iteration,
                ),
            )
            import_id = inserted_id(cursor)
            numbers: list[int] = []
            for entry in source.entries:
                row = conn.execute(
                    "INSERT INTO ticket_import_items (import_id, parent_item_id, depth, type,"
                    " title, description) VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        import_id,
                        numbers[entry.parent] if entry.parent is not None else None,
                        entry.depth,
                        entry.type,
                        entry.title,
                        entry.description,
                    ),
                )
                numbers.append(inserted_id(row))
        return import_id

    def _select(self, where: str, args: Iterable[object]) -> list[TicketImport]:
        # ``where`` ist ein fester Text dieses Moduls, keine Eingabe.
        query = (
            "SELECT i.*, (SELECT COUNT(*) FROM ticket_import_items e WHERE e.import_id = i.id)"  # noqa: S608
            " AS total, (SELECT COUNT(*) FROM ticket_import_items e WHERE e.import_id = i.id"
            f" AND e.state = 'done') AS done FROM ticket_imports i {where}"
        )
        with self._db.connect() as conn:
            return [_import(row) for row in conn.execute(query, tuple(args)).fetchall()]

    def get(self, import_id: int) -> TicketImport | None:
        found = self._select("WHERE i.id = ?", (import_id,))
        return found[0] if found else None

    def recent(self, user_id: int, limit: int = 20) -> list[TicketImport]:
        """Die letzten Importe aller; eine Vorschau sieht nur, wer sie hochgeladen hat."""
        return self._select(
            "WHERE i.state != 'draft' OR i.user_id = ? ORDER BY i.id DESC LIMIT ?", (user_id, limit)
        )

    def items(self, import_id: int) -> list[ImportItem]:
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM ticket_import_items WHERE import_id = ? ORDER BY id", (import_id,)
            ).fetchall()
        return [
            ImportItem(
                row["id"],
                row["parent_item_id"],
                row["depth"],
                row["type"],
                row["title"],
                row["description"],
                row["state"],
                row["work_item_id"],
            )
            for row in rows
        ]

    def retype(self, import_id: int, changes: dict[str, str]) -> bool:
        """Ersetzt Typen der Elemente einer Vorschau (alt → neu, seit 4.5.0)."""
        with self._db.transaction() as conn:
            row = conn.execute(
                "SELECT state FROM ticket_imports WHERE id = ?", (import_id,)
            ).fetchone()
            if row is None or row["state"] != DRAFT:
                return False
            conn.executemany(
                "UPDATE ticket_import_items SET type = ? WHERE import_id = ? AND type = ?",
                [(new, import_id, old) for old, new in changes.items()],
            )
        return True

    def configure(
        self,
        import_id: int,
        tenants: tuple[str, ...],
        assigned_to: str,
        due_on: date | None,
        fields: dict[str, dict[str, str]],
    ) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE ticket_imports SET tenants = ?, assigned_to = ?, due_on = ?, fields = ?"
                " WHERE id = ? AND state = ?",
                (
                    ", ".join(tenants),
                    assigned_to,
                    due_on.isoformat() if due_on else None,
                    json.dumps(fields, ensure_ascii=False),
                    import_id,
                    DRAFT,
                ),
            )

    def move(
        self, import_id: int, expected: tuple[str, ...], state: str, message: str = ""
    ) -> bool:
        """Wechselt den Zustand nur aus einem der erwarteten; False, wenn jemand schneller war."""
        finished = to_db_timestamp(utc_now()) if state in (DONE, STOPPED) else None
        marks = ", ".join("?" for _ in expected)
        with self._db.transaction() as conn:
            cursor = conn.execute(
                "UPDATE ticket_imports SET state = ?, message = ?, finished_at = ?"  # noqa: S608
                f" WHERE id = ? AND state IN ({marks})",
                (state, message, finished, import_id, *expected),
            )
            return cursor.rowcount == 1

    def state_of(self, import_id: int) -> str:
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT state FROM ticket_imports WHERE id = ?", (import_id,)
            ).fetchone()
        return row["state"] if row else ""

    def mark(self, item_id: int, state: str, work_item_id: int | None = None) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE ticket_import_items SET state = ?, work_item_id = ? WHERE id = ?",
                (state, work_item_id, item_id),
            )

    def discard(self, import_id: int) -> bool:
        with self._db.transaction() as conn:
            cursor = conn.execute(
                "DELETE FROM ticket_imports WHERE id = ? AND state = ?", (import_id, DRAFT)
            )
            return cursor.rowcount == 1

    def abandon_running(self) -> None:
        """Nach einem Neustart des Portals: Es läuft kein Thread mehr zu diesen Importen."""
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE ticket_imports SET state = ?, message = ?, finished_at = ?"
                " WHERE state IN (?, ?)",
                (STOPPED, INTERRUPTED, to_db_timestamp(utc_now()), RUNNING, STOPPING),
            )


def _import(row: sqlite3.Row) -> TicketImport:
    return TicketImport(
        id=row["id"],
        created_at=from_db_timestamp(row["created_at"]),
        user_id=row["user_id"],
        username=row["username"],
        file_name=row["file_name"],
        project=row["project"],
        parent_id=row["parent_id"],
        parent_type=row["parent_type"],
        parent_title=row["parent_title"],
        area=row["area"],
        iteration=row["iteration"],
        tenants=tuple(part.strip() for part in row["tenants"].split(",") if part.strip()),
        assigned_to=row["assigned_to"],
        due_on=date.fromisoformat(row["due_on"]) if row["due_on"] else None,
        state=row["state"],
        message=row["message"],
        finished_at=from_db_timestamp(row["finished_at"]) if row["finished_at"] else None,
        total=row["total"],
        done=row["done"],
        fields=json.loads(row["fields"]),
    )


def children_of(client: TicketClient, parent_id: int) -> list[Node]:
    """Was in Azure DevOps gerade unter dem Element hängt."""
    found = [node for node in map(parse_item, client.work_items([parent_id])) if node is not None]
    if not found or not found[0].child_ids:
        return []
    items = client.work_items(list(found[0].child_ids))
    return [node for node in map(parse_item, items) if node is not None]


def _same(node: Node, kind: str, title: str) -> bool:
    # ``parse_item`` kürzt lange Titel; verglichen wird, was beide haben.
    return (
        node.type.casefold() == kind.casefold()
        and node.title == title[: len(node.title)]
        and (len(node.title) == len(title) or len(node.title) >= 300)
    )


def already_there(client: TicketClient, parent_id: int, items: list[ImportItem]) -> list[str]:
    """Titel der obersten Ebene, die es unter dem Elternteil schon gibt."""
    nodes = children_of(client, parent_id)
    return [
        item.title
        for item in items
        if item.depth == 0 and any(_same(node, item.type, item.title) for node in nodes)
    ]


class Importer:
    """Legt die Elemente eines Imports an; ein Thread je Import."""

    def __init__(self, repository: ImportRepository, audit: AuditLog | None = None) -> None:
        self._repository = repository
        self._audit = audit

    def _draft(
        self, job: TicketImport, item: ImportItem, parent_id: int, known: frozenset[str]
    ) -> WorkItemDraft:
        return WorkItemDraft(
            project=job.project,
            title=item.title,
            description_html=description_html(item.description),
            due_date=job.due_on,
            assigned_to=job.assigned_to or None,
            parent_id=parent_id,
            tags=job.tenants,
            area_path=job.area or None,
            iteration_path=job.iteration or None,
            work_item_type=item.type,
            extra_fields=tuple(job.fields.get(item.type, {}).items()),
            known_fields=known,
        )

    def check(self, job: TicketImport, items: list[ImportItem], client: TicketClient) -> None:
        """Lässt Azure DevOps je Typ ein Element prüfen, ohne es zu speichern. Fehlt ein Pflichtfeld
        oder ein Recht, zeigt sich das hier, bevor die Hälfte angelegt ist."""
        for kind, _ in type_counts([item.type for item in items]):
            sample = next(item for item in items if item.type == kind)
            known = known_fields(client, job.project, kind)
            try:
                client.validate(self._draft(job, sample, job.parent_id, known))
            except AzureDevOpsError as exc:
                raise AzureDevOpsError(f"Typ „{kind}“ abgelehnt: {exc}") from None

    def start(self, import_id: int, client: TicketClient) -> bool:
        """Startet eine Vorschau oder setzt einen angehaltenen Import fort."""
        if not self._repository.move(import_id, (DRAFT, STOPPED), RUNNING):
            return False
        threading.Thread(
            target=self.run,
            args=(import_id, client),
            name=f"ticket-import-{import_id}",
            daemon=True,
        ).start()
        return True

    def run(self, import_id: int, client: TicketClient) -> None:
        repository = self._repository
        state, message = STOPPED, ""
        created: list[int] = []
        try:
            message = self._create_all(import_id, client, created)
            state = STOPPED if message else DONE
        except AzureDevOpsError as exc:
            message = str(exc)
        except Exception as exc:  # nie die Rohmeldung; der Import darf nicht auf „läuft“ stehen
            logger.error("Import %d: unerwarteter Fehler (%s)", import_id, type(exc).__name__)
            message = f"Unerwarteter Fehler ({type(exc).__name__})"
        repository.move(import_id, (RUNNING, STOPPING), state, message)
        logger.info("Import %d: %s", import_id, message or "fertig")
        self._note(import_id, created, "" if message == ON_REQUEST else message)

    def _note(self, import_id: int, created: list[int], reason: str) -> None:
        """Ein Eintrag im Änderungsprotokoll je Lauf, nicht je Element: Ein Import legt bis zu
        mehrere hundert Elemente an. Der Eintrag nennt ihre Nummern als Bereiche und nach einem
        Fehlschlag den Grund; je Element stehen die Nummern auf der Seite des Imports."""
        job = self._repository.get(import_id)
        if self._audit is None or job is None or not (created or reason):
            return
        target = f"{len(created)} unter #{job.parent_id}"
        if created:
            target += f": {number_list(created, 60 if reason else 120)}"
        if reason:
            target += f" (dann: {reason})"
        try:
            self._audit.record(
                job.username, "", ACTION_CREATED, target=target, outcome=FAILED if reason else "ok"
            )
        except Exception as exc:  # der Thread endet hier; der Import selbst ist vermerkt
            logger.error(
                "Import %d: Eintrag im Änderungsprotokoll fehlt (%s)", import_id, type(exc).__name__
            )

    def _create_all(self, import_id: int, client: TicketClient, created: list[int]) -> str:
        """Leer, wenn alles angelegt ist; sonst der Grund des Anhaltens. ``created`` füllt sich
        mit den Nummern dieses Laufs, auch wenn er mit einem Fehler endet."""
        repository = self._repository
        job = repository.get(import_id)
        if job is None:
            return "Der Import ist nicht mehr da."
        numbers: dict[int, int] = {}
        fields: dict[str, frozenset[str]] = {}
        for item in repository.items(import_id):
            if item.state == "done" and item.work_item_id is not None:
                numbers[item.id] = item.work_item_id
                continue
            if repository.state_of(import_id) != RUNNING:
                return ON_REQUEST
            parent_id = (
                numbers[item.parent_item_id] if item.parent_item_id is not None else job.parent_id
            )
            number = self._find(client, parent_id, item) if item.state == "sending" else None
            if number is None:
                if item.type not in fields:
                    fields[item.type] = known_fields(client, job.project, item.type)
                repository.mark(item.id, "sending")
                try:
                    number = client.create(self._draft(job, item, parent_id, fields[item.type]))
                except AzureDevOpsError as exc:
                    raise AzureDevOpsError(f"{item.type} „{item.title[:80]}“: {exc}") from None
            repository.mark(item.id, "done", number)
            numbers[item.id] = number
            created.append(number)
        return ""

    @staticmethod
    def _find(client: TicketClient, parent_id: int, item: ImportItem) -> int | None:
        for node in children_of(client, parent_id):
            if _same(node, item.type, item.title):
                return node.id
        return None
