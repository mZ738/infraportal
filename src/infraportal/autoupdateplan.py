"""Ablauf des automatischen Updates: Termin planen, aussetzen, sofort starten, Ergebnis melden.

Der Stand (geplanter Termin, ausgesetztes Paket, zuletzt gemeldetes Ergebnis) liegt als interner
Merker in den Einstellungen (``SettingsStore.meta``). Ein Termin bleibt, bis das Paket (seine
Prüfsumme) oder die Einstellungen sich ändern, die Aufgabe ihn genutzt hat oder das Zeitfenster
nach ihm verstrichen ist.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from . import __version__
from .audit import ACTOR_SYSTEM, AuditLog
from .autoupdate import (
    FAILED,
    OK,
    READY,
    WINDOW,
    AutoUpdateSettings,
    LastRun,
    Package,
    Plan,
    Status,
    StatusError,
    next_due,
    notice_text,
    read_status,
    version_key,
    write_plan,
)
from .config import Settings
from .db import Database, utc_now
from .jobs import JOB_AUTO_UPDATE, run_periodic
from .personalnotice import Notice, Send, deliver
from .repository import ROLE_ADMIN
from .runtime_settings import SettingsStore
from .shared import keep

logger = logging.getLogger(__name__)

STATE_KEY = "AUTO_UPDATE_STATE"
CHECK_SECONDS = 60
KIND = "portal.autoupdate"
PAGE = "/admin/settings#automatisches-update"


class PlanError(Exception):
    """Der Plan ließ sich nicht schreiben; die Meldung ist für die Anzeige."""


class GoneError(Exception):
    """Das Paket, für das die Aktion galt, gibt es so nicht mehr."""


@dataclass(frozen=True)
class State:
    sha256: str = ""
    version: str = ""
    due_at: str = ""
    """Geplanter Termin in UTC; leer = nichts geplant."""
    basis: str = ""
    """Einstellungen, mit denen der Termin entstand."""
    last_id: str = ""
    """Letztes Update beim Planen: Kommt ein neues dazu, ist der Termin verbraucht."""
    retry: str = ""
    """Prüfsumme des gescheiterten Pakets, das noch einmal versucht werden soll."""
    paused: str = ""
    """Prüfsumme des ausgesetzten Pakets."""
    reported: str = ""
    """Kennung des letzten gemeldeten Ergebnisses."""
    problem: str = ""

    @property
    def due(self) -> datetime | None:
        return datetime.fromisoformat(self.due_at) if self.due_at else None

    def unplanned(self) -> State:
        return replace(self, sha256="", version="", due_at="", basis="", last_id="")


def load_state(raw: str | None) -> State:
    """Der gespeicherte Stand; was nicht passt, zählt wie nicht gespeichert."""
    try:
        data = json.loads(raw or "{}")
        state = State(**{key: str(value) for key, value in data.items()})
        if state.due is not None and state.due.tzinfo is None:
            return State()
    except (ValueError, TypeError, AttributeError, RecursionError):
        return State()
    return state


@dataclass(frozen=True)
class View:
    """Was die Verwaltung zeigt."""

    status: Status | None
    error: str
    """Warum es keinen Stand der Aufgabe gibt."""
    stale: bool
    enabled: bool
    due: datetime | None
    package: Package | None
    paused: bool
    retrying: bool
    installable: bool
    problem: str

    @property
    def can_retry(self) -> bool:
        return bool(
            self.enabled
            and self.package
            and self.package.state == FAILED
            and not self.retrying
            and not self.stale
        )


class AutoUpdate:
    def __init__(self, settings: Settings, database: Database, send: Send | None) -> None:
        self._settings: AutoUpdateSettings = settings.auto_update
        self._zone: ZoneInfo = settings.display_timezone
        self._store = SettingsStore(database)
        self._audit = AuditLog(database, retention_days=settings.audit_retention_days)
        self._db = database
        self._send = send
        # Auch über den Neuaufbau beim Speichern einer Einstellung hinweg nur einer zugleich.
        self._lock: threading.Lock = keep(settings.database_path, "autoupdate.lock", threading.Lock)

    @property
    def available(self) -> bool:
        return self._settings.available

    # --- Lesen ------------------------------------------------------------------------------------

    def _status(self) -> Status:
        if self._settings.directory is None:
            raise StatusError("die Funktion ist hier nicht eingerichtet")
        return read_status(self._settings.directory)

    def _state(self) -> State:
        return load_state(self._store.meta(STATE_KEY))

    def _basis(self) -> str:
        own = self._settings
        days = "".join(str(day) for day in own.days)
        return f"{own.at}|{days}|{own.notice_hours}|{self._zone.key}"

    def planned(self, now: datetime | None = None) -> State | None:
        """Der geltende Termin; None, wenn nichts ansteht."""
        if not (self.available and self._settings.enabled):
            return None
        state = self._state()
        due = state.due
        if due is None or (now or utc_now()) > due + WINDOW or not _newer(state.version):
            return None
        return state

    def notice(self, *, with_version: bool, now: datetime | None = None) -> str:
        """Die Meldung an die Benutzer; leer, solange nichts geplant ist."""
        now = now or utc_now()
        state = self.planned(now)
        if state is None or state.due is None:
            return ""
        return notice_text(state.due, self._zone, now, state.version if with_version else "")

    def view(self, now: datetime | None = None) -> View:
        now = now or utc_now()
        state, planned = self._state(), self.planned(now)
        status, error = None, ""
        try:
            status = self._status()
        except StatusError as exc:
            error = str(exc)
        package = status.package if status else None
        return View(
            status=status,
            error=error,
            stale=status is None or status.stale(now),
            enabled=self._settings.enabled,
            due=planned.due if planned else None,
            package=package,
            paused=bool(package and package.sha256 and package.sha256 == state.paused),
            retrying=bool(package and package.sha256 and package.sha256 == state.retry),
            installable=bool(status and self._installable(status, state)),
            problem=state.problem,
        )

    # --- Planen -----------------------------------------------------------------------------------

    def _installable(self, status: Status, state: State) -> bool:
        package = status.package
        if package is None or not _newer(package.version, status.installed):
            return False
        return package.state == READY or (package.state == FAILED and package.sha256 == state.retry)

    def _decide(self, state: State, status: Status | None, now: datetime) -> State:
        """Der neue Stand; ändert nichts außerhalb."""
        due = state.due
        open_plan = due is not None and now <= due + WINDOW and _newer(state.version)
        if not self._settings.enabled:
            return state.unplanned()
        if status is None or status.stale(now):
            # Ohne aktuelle Meldung nichts Neues zusagen. Was angekündigt ist, bleibt stehen.
            if not open_plan:
                return state.unplanned()
            if state.basis == self._basis():
                return state
            return self._scheduled(state, state.sha256, state.version, state.last_id, now)
        running = status.running
        if running is not None and now - running.started_at <= WINDOW:
            return state
        last_id = status.last.id if status.last else ""
        if due is not None and state.last_id != last_id:
            # Die Aufgabe hat den Termin genutzt: Ein zweiter Versuch braucht eine neue Freigabe.
            state, open_plan = replace(state.unplanned(), retry=""), False
        package = status.package
        if package is None or not self._installable(status, state):
            return state.unplanned()
        if package.sha256 == state.paused:
            return state.unplanned()
        if open_plan and state.sha256 == package.sha256 and state.basis == self._basis():
            return state
        return self._scheduled(state, package.sha256, package.version, last_id, now)

    def _scheduled(
        self, state: State, sha256: str, version: str, last_id: str, now: datetime
    ) -> State:
        return replace(
            state,
            sha256=sha256,
            version=version,
            due_at=next_due(self._settings, self._zone, now).isoformat(),
            basis=self._basis(),
            last_id=last_id,
        )

    def _apply(self, old: State, new: State) -> None:
        """Erst die Datei, dann der Merker: Angekündigt wird nur, was die Aufgabe auch liest."""
        assert self._settings.directory is not None  # noqa: S101 - nur mit available
        plan = Plan(
            enabled=self._settings.enabled,
            due_at=new.due,
            version=new.version,
            sha256=new.sha256,
            retry=bool(new.sha256) and new.retry == new.sha256,
        )
        try:
            write_plan(self._settings.directory, plan)
        except OSError as exc:
            problem = f"Der Plan für die Aufgabe ist nicht schreibbar ({type(exc).__name__})."
            self._save(old, replace(old, problem=problem))
            raise PlanError(problem) from None
        self._save(old, replace(new, problem=""))

    def _save(self, old: State, new: State) -> None:
        if new != old:
            self._store.set_meta(STATE_KEY, json.dumps(asdict(new)))

    def run(self, now: datetime | None = None) -> str:
        """Ein Takt: Ergebnis melden, Termin nachführen; liefert die Kurzfassung für „Info“."""
        if not self.available:
            return "nicht eingerichtet"
        now = now or utc_now()
        fresh: LastRun | None = None
        with self._lock:
            old = self._state()
            error = ""
            status: Status | None = None
            try:
                status = self._status()
            except StatusError as exc:
                error = str(exc)
            if status is not None and status.last and status.last.id != old.reported:
                # Vor dem Versand gemerkt: lieber einmal zu wenig als jede Minute.
                fresh = status.last
                marked = replace(old, reported=fresh.id)
                self._save(old, marked)
                old = marked
        if fresh is not None:
            self._report(fresh, now)
        with self._lock:
            old = self._state()
            new = self._decide(old, status, now)
            self._apply(old, new)
        if new.due_at and new.due_at != old.due_at:
            self._audit.record(
                ACTOR_SYSTEM, "", "Automatisches Update eingeplant", target=self._target(new)
            )
        if error:
            return f"Stand der Aufgabe: {error}"
        return f"geplant: {self._target(new)}" if new.due_at else "nichts geplant"

    def _target(self, state: State) -> str:
        due = state.due
        when = f", {due.astimezone(self._zone):%d.%m.%Y %H:%M}" if due else ""
        return f"Version {state.version}{when}"

    # --- Aktionen der Admins ----------------------------------------------------------------------

    def _act(self, sha256: str, change: Callable[[State, Status | None, datetime], State]) -> str:
        """Eine Aktion für genau das Paket, das der Admin vor sich hatte; liefert das Ziel für
        das Änderungsprotokoll."""
        now = utc_now()
        with self._lock:
            old = self._state()
            status: Status | None = None
            try:
                status = self._status()
            except StatusError:
                status = None
            package = status.package if status else None
            if not sha256 or sha256 not in (old.sha256, package.sha256 if package else ""):
                raise GoneError
            version = package.version if package and package.sha256 == sha256 else old.version
            new = change(old, status, now)
            self._apply(old, new)
        return self._target(new) if new.due_at else f"Version {version}"

    def pause(self, sha256: str) -> str:
        """Setzt das Paket aus. Geht auch ohne aktuelle Meldung der Aufgabe."""
        return self._act(
            sha256, lambda state, _status, _now: replace(state.unplanned(), paused=sha256)
        )

    def _replan(self, state: State, status: Status | None, now: datetime) -> State:
        new = self._decide(state, status, now)
        if not new.due_at:
            raise GoneError
        return new

    def resume(self, sha256: str) -> str:
        return self._act(
            sha256, lambda state, status, now: self._replan(replace(state, paused=""), status, now)
        )

    def retry(self, sha256: str) -> str:
        return self._act(
            sha256,
            lambda state, status, now: self._replan(
                replace(state.unplanned(), paused="", retry=sha256), status, now
            ),
        )

    def start_now(self, sha256: str) -> str:
        def change(state: State, status: Status | None, now: datetime) -> State:
            if status is None or status.stale(now):
                raise GoneError
            planned = self._replan(replace(state, paused=""), status, now)
            due = now.astimezone(UTC).replace(microsecond=0)
            return replace(planned, due_at=due.isoformat())

        return self._act(sha256, change)

    # --- Ergebnis ---------------------------------------------------------------------------------

    def _report(self, last: LastRun, now: datetime) -> None:
        good = last.result == OK
        way = " → ".join(part for part in (last.from_version, last.to_version) if part)
        detail = ": ".join(part for part in (way, last.message) if part)
        self._audit.record(
            ACTOR_SYSTEM,
            "",
            f"Automatisches Update {last.label}",
            target=detail,
            outcome="ok" if good else "Fehler",
        )
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT id FROM users WHERE role = ? AND disabled_at IS NULL ORDER BY id",
                (ROLE_ADMIN,),
            ).fetchall()
        admins = [row["id"] for row in rows]
        notice = Notice(
            kind=KIND,
            key=now.astimezone(self._zone).date().isoformat(),
            title="Automatisches Update des Portals: "
            + ("erfolgreich" if good else "nicht gelungen"),
            intro=f"Das automatische Update ist {last.label}.",
            line=detail or "Einzelheiten in der Verwaltung",
            link=PAGE,
        )
        deliver(self._send, admins, notice, logger=logger, label="Automatisches Update")


def _newer(version: str, installed: str = "") -> bool:
    return version_key(version) > max(version_key(installed), version_key(__version__))


async def run_auto_update(service: AutoUpdate, database: Database) -> None:
    await run_periodic(
        JOB_AUTO_UPDATE,
        service.run,
        interval=CHECK_SECONDS,
        first_delay=5,
        log=logger,
        database=database,
        summary=lambda text: text,
        expected=(PlanError,),
    )
