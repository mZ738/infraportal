"""Server / Systeme: automatischer Start eines Dienstes (seit 3.51.0).

Je Dienst eines Servers lässt sich einstellen, dass das Portal ihn wieder startet, wenn er bei
einer Abfrage steht: bis zu drei Versuche, dazwischen eine Wartezeit. Vorgabe ist „keiner“.

Anders als „Dienst starten“ von Hand läuft das mit dem Konto der Inventarisierung, also nur an
Windows-Servern, die das Portal selbst abfragt (Inventarisierung „automatisch“). Angestoßen
wird es nach jeder gespeicherten Abfrage, der vollen wie dem kurzen Lauf. Solange Versuche
offen sind, meldet die Prüfung „Dienst steht“ den Dienst nicht: Der Alarm kommt erst, wenn die
Versuche nichts gebracht haben (``AutoStartStore.pending``, ``checks.CheckService``).

Eine Folge von Versuchen endet, sobald der Dienst läuft; steht er später wieder, beginnt eine
neue. Jeder Versuch steht im Änderungsprotokoll (Akteur „Automatischer Start“).

Seit 3.62.0 sind die Abhängigkeiten eine eigene Einstellung je Dienst (``set_requirements``,
Baum in ``dependencies.py``); der automatische Start nutzt sie als Voraussetzungen.

Seit 3.60.0 kann ein Dienst Voraussetzungen haben: andere Dienste desselben oder eines anderen
Servers, die laufen müssen (alle oder einer). Solange sie nicht laufen, startet das Portal den
Dienst nicht und verbraucht keinen Versuch. Maßgeblich ist der Stand der letzten Abfrage des
Servers der Voraussetzung. Sobald eine Voraussetzung läuft (nach ihrer Abfrage oder nach ihrem
eigenen automatischen Start), kommen die wartenden Dienste an die Reihe. Wartet ein Dienst auf
etwas, das das Portal nicht gerade selbst startet, hält nichts den Alarm zurück
(``AutoStartStore.waiting``).
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime

from ..audit import AuditLog
from ..db import Database, from_db_timestamp, to_db_timestamp, utc_now
from ..shared import keep
from .config import InventorySettings
from .control import ControlError, ServerControl
from .models import INVENTORY_AUTO

logger = logging.getLogger("infraportal.systems.autostart")

MAX_ATTEMPTS = 3
MIN_WAIT_MINUTES = 1
MAX_WAIT_MINUTES = 60
DEFAULT_WAIT_MINUTES = 5
MAX_REQUIREMENTS = 10
MAX_SUGGESTIONS = 20
MAX_QUERY = 100
ACTOR = "Automatischer Start"
AUDIT_ACTION = "Dienst automatisch starten"
RUNNING = "Running"

# Ein Dienst ist „fällig“, wenn er steht, sich starten ließe und noch Versuche offen sind, und
# das Portal den Server selbst abfragt. Fester Text, nie eine Eingabe.
_DUE = (
    "SELECT a.*, y.name AS host FROM service_autostart a"
    " JOIN systems y ON y.id = a.system_id"
    " JOIN system_services s ON s.system_id = a.system_id AND s.name = a.name"
    " WHERE a.attempts > 0 AND a.tries < a.attempts AND y.inventory = ?"
    " AND y.os_family = 'windows' AND s.status = 'Stopped' AND s.start_type <> 'Disabled'"
)
# Voraussetzungen mit dem Stand der letzten Abfrage ihres Servers; '' = nicht gemeldet.
_REQUIREMENTS = (
    "SELECT r.system_id, r.name, r.req_system_id, r.req_name, y.name AS server,"
    " COALESCE(s.status, '') AS status FROM service_requirements r"
    " JOIN systems y ON y.id = r.req_system_id"
    " LEFT JOIN system_services s ON s.system_id = r.req_system_id AND s.name = r.req_name"
)

Key = tuple[int, str]
"""Ein Dienst: Nummer des Servers und Name."""


class RequirementError(ValueError):
    """Voraussetzungen, die sich so nicht speichern lassen."""


@dataclass(frozen=True)
class Requirement:
    """Ein Dienst, der laufen muss, mit dem Stand der letzten Abfrage seines Servers."""

    system_id: int
    server: str
    name: str
    status: str = ""
    display_name: str = ""

    @property
    def met(self) -> bool:
        return self.status == RUNNING

    @property
    def key(self) -> Key:
        return (self.system_id, self.name)

    def title(self, own_system_id: int) -> str:
        """Auf demselben Server nur der Dienst, sonst mit dem Server davor."""
        return self.name if self.system_id == own_system_id else f"{self.server}: {self.name}"

    def entry(self, own_system_id: int) -> str:
        """So, wie die Voraussetzung im Formular eingegeben wird."""
        return self.name if self.system_id == own_system_id else f"{self.server}/{self.name}"


@dataclass(frozen=True)
class AutoStart:
    """Einstellung und Stand eines Dienstes."""

    name: str
    attempts: int
    wait_minutes: int
    tries: int = 0
    """Fehlgeschlagene Versuche der laufenden Folge; 0, sobald der Dienst wieder läuft."""
    last_try_at: datetime | None = None
    last_result: str = ""
    system_id: int = 0
    require_any: bool = False
    """Eine laufende Voraussetzung genügt; sonst müssen alle laufen."""
    requirements: tuple[Requirement, ...] = ()
    ignore_requirements: bool = False
    """Der Start wartet nicht auf die Abhängigkeiten (seit 3.62.0); sie stehen nur im Baum."""

    @property
    def unmet(self) -> tuple[Requirement, ...]:
        return tuple(item for item in self.requirements if not item.met)

    @property
    def blocked(self) -> bool:
        """Die Voraussetzungen erlauben den Start gerade nicht."""
        if self.ignore_requirements or not self.requirements:
            return False
        unmet = len(self.unmet)
        return unmet == len(self.requirements) if self.require_any else unmet > 0

    @property
    def unmet_titles(self) -> str:
        return ", ".join(item.title(self.system_id) for item in self.unmet)

    @property
    def requirement_titles(self) -> str:
        return ", ".join(item.title(self.system_id) for item in self.requirements)


@dataclass(frozen=True)
class Waiting:
    """Ein Dienst, der steht und auf eine Voraussetzung wartet, die niemand gerade startet."""

    system_id: int
    server: str
    name: str
    requirements: str


def _entry(row: object, requirements: tuple[Requirement, ...] = ()) -> AutoStart:
    at = row["last_try_at"]  # type: ignore[index]
    return AutoStart(
        row["name"],  # type: ignore[index]
        row["attempts"],  # type: ignore[index]
        row["wait_minutes"],  # type: ignore[index]
        row["tries"],  # type: ignore[index]
        from_db_timestamp(at) if at else None,
        row["last_result"],  # type: ignore[index]
        row["system_id"],  # type: ignore[index]
        bool(row["require_any"]),  # type: ignore[index]
        requirements,
        bool(row["ignore_requirements"]),  # type: ignore[index]
    )


def _held(entries: Sequence[AutoStart]) -> set[Key]:
    """Fällige Dienste, die das Portal gerade selbst zum Laufen bringt.

    Ohne offene Voraussetzung ist das jeder fällige Dienst. Ein wartender Dienst zählt dazu, wenn
    das, worauf er wartet, selbst dazugehört: Dann kommt er gleich danach an die Reihe.
    """
    held = {(entry.system_id, entry.name) for entry in entries if not entry.blocked}
    changed = True
    while changed:
        changed = False
        for entry in entries:
            key = (entry.system_id, entry.name)
            if key in held:
                continue
            coming = [item.key in held for item in entry.unmet]
            if any(coming) if entry.require_any else all(coming):
                held.add(key)
                changed = True
    return held


class AutoStartStore:
    def __init__(self, database: Database) -> None:
        self._db = database

    @staticmethod
    def _requirements(
        conn: object, system_id: int | None = None
    ) -> dict[Key, tuple[Requirement, ...]]:
        sql, params = _REQUIREMENTS, ()
        if system_id is not None:
            sql, params = sql + " WHERE r.system_id = ?", (system_id,)
        found: dict[Key, list[Requirement]] = {}
        for row in conn.execute(sql + " ORDER BY y.name, r.req_name", params):  # type: ignore[attr-defined]
            found.setdefault((row["system_id"], row["name"]), []).append(
                Requirement(row["req_system_id"], row["server"], row["req_name"], row["status"])
            )
        return {key: tuple(items) for key, items in found.items()}

    def for_system(self, system_id: int) -> dict[str, AutoStart]:
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM service_autostart WHERE system_id = ?", (system_id,)
            ).fetchall()
            requirements = self._requirements(conn, system_id)
        return {
            row["name"]: _entry(row, requirements.get((system_id, row["name"]), ())) for row in rows
        }

    def save(
        self,
        system_id: int,
        name: str,
        attempts: int,
        wait_minutes: int,
        *,
        require_any: bool = False,
        ignore_requirements: bool = False,
    ) -> None:
        """Einstellung setzen; 0 Versuche löscht sie. Eine laufende Folge beginnt neu.

        Die Abhängigkeiten des Dienstes bleiben, wie sie sind (``set_requirements``, seit
        3.62.0 eine eigene Einstellung)."""
        if not 0 <= attempts <= MAX_ATTEMPTS:
            raise ValueError(f"Versuche von 0 bis {MAX_ATTEMPTS}.")
        if not MIN_WAIT_MINUTES <= wait_minutes <= MAX_WAIT_MINUTES:
            raise ValueError(f"Wartezeit von {MIN_WAIT_MINUTES} bis {MAX_WAIT_MINUTES} Minuten.")
        own = (system_id, name)
        with self._db.transaction() as conn:
            conn.execute("DELETE FROM service_autostart WHERE system_id = ? AND name = ?", own)
            if attempts:
                conn.execute(
                    "INSERT INTO service_autostart (system_id, name, attempts, wait_minutes,"
                    " require_any, ignore_requirements) VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        system_id,
                        name,
                        attempts,
                        wait_minutes,
                        int(require_any and not ignore_requirements),
                        int(ignore_requirements),
                    ),
                )

    def requirements_for(self, system_id: int) -> dict[str, tuple[Requirement, ...]]:
        """Je Dienst des Servers seine Abhängigkeiten, mit oder ohne automatischen Start."""
        with self._db.connect() as conn:
            found = self._requirements(conn, system_id)
        return {name: items for (_, name), items in found.items()}

    def set_requirements(self, system_id: int, name: str, requirements: Sequence[Key]) -> None:
        """Abhängigkeiten eines Dienstes ersetzen; eine leere Liste löscht sie (seit 3.62.0).

        Unabhängig vom automatischen Start: Der nutzt die Liste, wenn er eingestellt ist."""
        wanted = list(dict.fromkeys(requirements))
        if len(wanted) > MAX_REQUIREMENTS:
            raise RequirementError(f"Höchstens {MAX_REQUIREMENTS} Abhängigkeiten je Dienst.")
        own = (system_id, name)
        if own in wanted:
            raise RequirementError("Ein Dienst kann nicht von sich selbst abhängen.")
        with self._db.transaction() as conn:
            conn.execute("DELETE FROM service_requirements WHERE system_id = ? AND name = ?", own)
            if not wanted:
                return
            # Kein Kreis: Zwei Dienste, die aufeinander warten, starteten beide nie.
            edges: dict[Key, set[Key]] = {}
            for row in conn.execute(
                "SELECT system_id, name, req_system_id, req_name FROM service_requirements"
            ):
                edges.setdefault((row["system_id"], row["name"]), set()).add(
                    (row["req_system_id"], row["req_name"])
                )
            todo, seen = list(wanted), set()
            while todo:
                key = todo.pop()
                if key == own:
                    raise RequirementError(
                        "Die Abhängigkeiten bilden einen Kreis: Eine davon hängt selbst von"
                        " diesem Dienst ab."
                    )
                if key not in seen:
                    seen.add(key)
                    todo.extend(edges.get(key, ()))
            conn.executemany(
                "INSERT INTO service_requirements (system_id, name, req_system_id, req_name)"
                " VALUES (?, ?, ?, ?)",
                [(system_id, name, *key) for key in wanted],
            )

    def reset_running(self, system_id: int) -> None:
        """Dienste, die wieder laufen, haben ihre Versuche wieder alle vor sich."""
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE service_autostart SET tries = 0 WHERE system_id = ? AND tries > 0"
                " AND name IN (SELECT name FROM system_services WHERE system_id = ?"
                " AND status = 'Running')",
                (system_id, system_id),
            )

    def _due(
        self, system_id: int | None = None, name: str | None = None
    ) -> list[tuple[str, AutoStart]]:
        """Fällige Dienste mit dem Namen ihres Servers, ob sie gerade warten müssen oder nicht."""
        sql, params = _DUE, (INVENTORY_AUTO,)
        if system_id is not None:
            sql, params = sql + " AND a.system_id = ?", (*params, system_id)
        if name is not None:
            sql, params = sql + " AND a.name = ?", (*params, name)
        with self._db.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
            requirements = self._requirements(conn, system_id) if rows else {}
        return [
            (row["host"], _entry(row, requirements.get((row["system_id"], row["name"]), ())))
            for row in rows
        ]

    def due(self, system_id: int, name: str | None = None) -> list[AutoStart]:
        """Dienste des Servers, für die ein Versuch ansteht; ``blocked`` sagt, ob er warten muss."""
        return [entry for _, entry in self._due(system_id, name)]

    def host(self, system_id: int) -> str:
        with self._db.connect() as conn:
            row = conn.execute("SELECT name FROM systems WHERE id = ?", (system_id,)).fetchone()
        return row["name"] if row else ""

    def dependents(self, system_id: int) -> list[int]:
        """Server mit Diensten, die auf einen Dienst dieses Servers warten können."""
        with self._db.connect() as conn:
            return [
                row["system_id"]
                for row in conn.execute(
                    "SELECT DISTINCT system_id FROM service_requirements WHERE req_system_id = ?"
                    " ORDER BY system_id",
                    (system_id,),
                )
            ]

    def suggest(
        self, system_id: int, name: str, query: str, limit: int = MAX_SUGGESTIONS
    ) -> list[Requirement]:
        """Gemeldete Dienste aus dem Inventar, die zur Eingabe passen (Formular, seit 3.60.0).

        ``Server/Dienst`` sucht den Dienst auf Servern, deren Name so beginnt; sonst passt die
        Eingabe auf Name oder Anzeigename eines Dienstes oder auf den Namen eines Servers.
        Dienste desselben Servers stehen vorn; der Dienst selbst fehlt.
        """
        term = query.strip()[:MAX_QUERY].replace(chr(92), "/")
        if not term:
            return []

        def like(text: str, *, start: bool = False) -> str:
            escaped = text.replace("!", "!!").replace("%", "!%").replace("_", "!_")
            return f"{escaped}%" if start else f"%{escaped}%"

        server, separator, wanted = term.partition("/")
        if separator:
            where = (
                "y.name LIKE ? ESCAPE '!' AND (s.name LIKE ? ESCAPE '!'"
                " OR s.display_name LIKE ? ESCAPE '!')"
            )
            service = like(wanted.strip())
            params: tuple[object, ...] = (like(server.strip(), start=True), service, service)
        else:
            where = (
                "(s.name LIKE ? ESCAPE '!' OR s.display_name LIKE ? ESCAPE '!'"
                " OR (y.id <> ? AND y.name LIKE ? ESCAPE '!'))"
            )
            params = (like(term), like(term), system_id, like(term))
        with self._db.connect() as conn:
            rows = conn.execute(
                # where ist einer von zwei festen Texten, die Eingabe steht nur in den Parametern.
                "SELECT y.id, y.name AS server, s.name, s.display_name, s.status"  # noqa: S608
                " FROM system_services s JOIN systems y ON y.id = s.system_id"
                f" WHERE {where} AND NOT (y.id = ? AND s.name = ?)"
                " ORDER BY y.id <> ?, y.name COLLATE NOCASE, s.name COLLATE NOCASE LIMIT ?",
                (*params, system_id, name, system_id, limit),
            ).fetchall()
        return [
            Requirement(row["id"], row["server"], row["name"], row["status"], row["display_name"])
            for row in rows
        ]

    def pending(self) -> dict[int, set[str]]:
        """Je Server die Dienste, die stehen und die das Portal gerade selbst zum Laufen bringt."""
        found: dict[int, set[str]] = {}
        for system_id, name in _held([entry for _, entry in self._due()]):
            found.setdefault(system_id, set()).add(name)
        return found

    def waiting(self) -> list[Waiting]:
        """Fällige Dienste, die auf eine Voraussetzung warten, die niemand gerade startet."""
        due = self._due()
        held = _held([entry for _, entry in due])
        return [
            Waiting(entry.system_id, host, entry.name, entry.unmet_titles)
            for host, entry in due
            if entry.blocked and (entry.system_id, entry.name) not in held
        ]

    def record(self, system_id: int, name: str, *, ok: bool, result: str, now: datetime) -> None:
        """Ergebnis eines Versuchs. Nach einem Erfolg läuft der Dienst und die Folge ist zu Ende."""
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE service_autostart SET tries = CASE WHEN ? THEN 0 ELSE tries + 1 END,"
                " last_try_at = ?, last_result = ? WHERE system_id = ? AND name = ?",
                (int(ok), to_db_timestamp(now), result[:300], system_id, name),
            )
            if ok:
                conn.execute(
                    "UPDATE system_services SET status = 'Running'"
                    " WHERE system_id = ? AND name = ?",
                    (system_id, name),
                )


class AutoStarter:
    """Startet fällige Dienste nach einer Abfrage, je Dienst in einem eigenen Thread."""

    def __init__(
        self,
        database: Database,
        settings: InventorySettings,
        *,
        control: ServerControl | None = None,
        audit: AuditLog | None = None,
    ) -> None:
        self.store = AutoStartStore(database)
        self._settings = settings
        self.control = control or ServerControl(settings)
        self._audit = audit or AuditLog(database, retention_days=None)
        # Je Datenbank, nicht je Objekt: Das Speichern einer Einstellung baut die Anwendung neu,
        # eine laufende Folge lebt weiter und darf keine zweite neben sich bekommen.
        self._running: set[tuple[int, str]] = keep(database.path, "autostart.running", set)
        self._guard: threading.Lock = keep(database.path, "autostart.guard", threading.Lock)
        self.wait: Callable[[float], None] = time.sleep
        self.clock: Callable[[], datetime] = utc_now
        self.threads: list[threading.Thread] = []
        """Die gestarteten Folgen (Tests warten darauf)."""

    @property
    def active(self) -> bool:
        """Kann das Portal überhaupt starten: Abfrage an und ein Konto hinterlegt."""
        return self._settings.enabled and self._settings.has_account

    def pending(self) -> dict[int, set[str]]:
        """Dienste, deren Alarm noch wartet; leer, wenn das Portal nicht starten kann."""
        return self.store.pending() if self.active else {}

    def waiting(self) -> list[Waiting]:
        """Dienste, die an einer Voraussetzung hängen; leer, wenn das Portal nicht starten kann."""
        return self.store.waiting() if self.active else []

    def after_store(self, system_id: int, host: str) -> None:
        """Nach einer gespeicherten Abfrage: Folgen für die fälligen Dienste anstoßen.

        Auch für Dienste anderer Server, die auf einen Dienst dieses Servers gewartet haben.
        """
        if not self.active:
            return
        self.store.reset_running(system_id)
        self._kick(system_id, host)
        for other in self.store.dependents(system_id):
            if other != system_id:
                self._kick(other, self.store.host(other))

    def _kick(self, system_id: int, host: str) -> None:
        if not host:
            return
        for entry in self.store.due(system_id):
            if entry.blocked:
                continue
            key = (system_id, entry.name)
            with self._guard:
                if key in self._running:
                    continue
                self._running.add(key)
            thread = threading.Thread(
                target=self._sequence,
                args=(system_id, host, entry.name),
                name="service-autostart",
                daemon=True,
            )
            self.threads.append(thread)
            thread.start()

    def _startable(self, system_id: int, name: str) -> AutoStart | None:
        """Jedes Mal neu gelesen: Die Einstellung kann sich geändert haben, der Dienst inzwischen
        laufen, der Server nicht mehr „automatisch“ sein oder eine Voraussetzung stehen."""
        found = self.store.due(system_id, name)
        return found[0] if found and not found[0].blocked else None

    def _sequence(self, system_id: int, host: str, name: str) -> None:
        started = False
        try:
            while True:
                entry = self._startable(system_id, name)
                if entry is None:
                    return
                if entry.tries:
                    self.wait(entry.wait_minutes * 60)
                    if self._startable(system_id, name) is None:
                        return
                number = f"Versuch {entry.tries + 1} von {entry.attempts}"
                try:
                    self.control.start_service(
                        host, name, self._settings.username, self._settings.password
                    )
                except ControlError as exc:
                    ok, result = False, str(exc)
                else:
                    ok, result = True, "gestartet"
                self.store.record(system_id, name, ok=ok, result=result, now=self.clock())
                logger.info("Automatischer Start %s auf %s, %s: %s", name, host, number, result)
                self._audit.record(
                    ACTOR,
                    "",
                    AUDIT_ACTION,
                    target=f"{host}: {name}, {number}"
                    + ("" if ok else f": fehlgeschlagen ({result})"),
                    outcome="ok" if ok else "fehlgeschlagen",
                )
                if ok:
                    started = True
                    return
        except Exception:
            logger.exception("Automatischer Start %s auf %s abgebrochen", name, host)
        finally:
            with self._guard:
                self._running.discard((system_id, name))
            if started:
                self._after_start(system_id, host)

    def _after_start(self, system_id: int, host: str) -> None:
        """Was auf diesen Dienst gewartet hat, kommt jetzt an die Reihe."""
        try:
            for other in self.store.dependents(system_id):
                self._kick(other, host if other == system_id else self.store.host(other))
        except Exception:
            logger.exception("Wartende Dienste nach dem Start auf %s nicht angestoßen", host)
