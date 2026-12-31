"""Das Portal fragt Server selbst ab: Windows seit 1.36.0 (WinRM, PowerShell, Status mit Grund),
seit 2.16.0 Linux-Server per SSH (linux.py).

Abgefragt werden Systeme mit Inventarisierung „automatisch“. Der Block, der auf dem Server läuft,
ist abfrage.ps1, derselbe wie im Sammelskript. Ein Lauf alle 15 Minuten nimmt die fälligen
Systeme: nach Erfolg im Abstand ``interval_hours``, nach einem Fehler ebenso, bis der Fehler
``pause_after_days`` anhält; danach ein Versuch alle ``retry_days`` (wie die Überwachung der
Zertifikate).

Das Passwort des Kontos steht nur im Speicher; Fehlermeldungen der Bibliothek werden auf einen
Grund und eine gekürzte, bereinigte Meldung abgebildet, nie ungefiltert gespeichert.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path

from ..db import Database, from_db_timestamp, to_db_timestamp, utc_now
from ..integrations.net import allowed, port_open, resolve_host
from ..integrations.remote import (
    REASON_ACCESS,
    REASON_AUTH,
    REASON_BLOCKED,
    REASON_HOSTKEY,
    REASON_NO_ACCOUNT,
    REASON_QUERY,
    REASON_TIMEOUT,
    REASON_TITLES,
    REASON_UNREACHABLE,
    REASON_UNRESOLVABLE,
    Outcome,
    clean,
    remote_text,
)
from ..integrations.ssh.client import HostKeys, SshQueryError
from ..integrations.winrm.client import ACCESS_WORDS, classify, execute_ps
from ..integrations.winrm.powershell import ps_literal
from ..jobs import JOB_INVENTORY, JOB_STATE, record_job, run_periodic
from ..shared import keep
from .config import InventorySettings
from .models import INVENTORY_AUTO
from .report_parse import ReportError, parse_report, parse_state
from .repositories import SystemRepository

logger = logging.getLogger(__name__)

SCRIPT = (Path(__file__).parent / "abfrage.ps1").read_text(encoding="utf-8")
SCHEDULER_TICK_SECONDS = 15 * 60
STATE_TICK_SECONDS = 60
"""So oft sieht der kurze Lauf (seit 3.2.0) nach, ob ein Server fällig ist."""

RESULT_OK = "ok"
RESULT_FAILED = "failed"

METHOD_WINRM = "winrm"
METHOD_SSH = "ssh"
METHOD_TITLES = {METHOD_WINRM: "WinRM", METHOD_SSH: "SSH"}
# Kurzwörter aus integrations/ssh/client.py (SshQueryError) → Gründe dieser Liste.
_SSH_REASONS = {
    "no_account": REASON_NO_ACCOUNT,
    "auth": REASON_AUTH,
    "timeout": REASON_TIMEOUT,
    "unreachable": REASON_UNREACHABLE,
    "hostkey": REASON_HOSTKEY,
    "query": REASON_QUERY,
}
SETTING_REASONS = frozenset({REASON_NO_ACCOUNT, REASON_BLOCKED})
"""Fragen der Einstellung, kein Ausfall: Sie führen nicht zur automatischen Pause."""


@dataclass(frozen=True)
class InventoryState:
    result: str
    reason: str
    error: str
    last_check_at: datetime | None
    last_success_at: datetime | None
    failing_since: datetime | None
    paused_at: datetime | None

    @property
    def reason_title(self) -> str:
        return REASON_TITLES.get(self.reason, self.reason)

    @property
    def failed(self) -> bool:
        return self.result == RESULT_FAILED


Query = Callable[[str, InventorySettings], Outcome]


def check_target(
    host: str,
    settings: InventorySettings,
    resolve: Callable[[str, int], list[str]] = resolve_host,
    method: str = METHOD_WINRM,
) -> Outcome | None:
    """Vorprüfung ohne Verbindung: Konto da, Name auflösbar, Adresse erlaubt. None = weiter."""
    if method == METHOD_SSH and not settings.has_ssh:
        return Outcome(
            reason=REASON_NO_ACCOUNT,
            error="Kein SSH-Schlüssel erzeugt (Verwaltung → Anbindungen)",
        )
    if method == METHOD_WINRM and not settings.has_account:
        return Outcome(
            reason=REASON_NO_ACCOUNT, error="Kein Konto hinterlegt (Verwaltung → Anbindungen)"
        )
    try:
        addresses = resolve(host, settings.ssh_port if method == METHOD_SSH else settings.port)
    except (OSError, UnicodeError):
        return Outcome(reason=REASON_UNRESOLVABLE, error=f"„{host}“ lässt sich nicht auflösen")
    if not addresses:
        return Outcome(reason=REASON_UNRESOLVABLE, error=f"„{host}“ lässt sich nicht auflösen")
    if not any(allowed(a, settings.extra_networks) for a in addresses):
        shown = ", ".join(addresses[:3])
        return Outcome(reason=REASON_BLOCKED, error=f"Adresse nicht erlaubt ({shown})")
    return None


def build_script(
    folders: Iterable[str] = (), folder_seconds: int = 20, *, state: bool = False
) -> str:
    """abfrage.ps1 als Aufruf; die Ordner (seit 2.11.0) gehen als Argumente hinein.

    Vor den Ordnern steht seit 2.12.0 die Zeit, die sie zusammen haben. Mit ``state`` (seit
    3.2.0) bekommt der Block nur das Argument „state“ und liest den kurzen Lauf.
    """
    if state:
        return "& {\n" + SCRIPT + "\n} 'state' | ConvertTo-Json -Depth 6 -Compress"
    paths = list(folders)
    arguments = "".join(" " + ps_literal(folder) for folder in paths)
    if paths:
        arguments = f" {int(folder_seconds)}" + arguments
    return "& {\n" + SCRIPT + "\n}" + arguments + " | ConvertTo-Json -Depth 6 -Compress"


def winrm_query(host: str, settings: InventorySettings, *, state: bool = False) -> Outcome:
    """Führt abfrage.ps1 über PowerShell-Remoting aus und liefert das Objekt als dict."""
    if state:
        script = build_script(state=True)
    else:
        script = build_script(settings.folders, settings.folder_seconds)
    # Die Ordner verlängern die Abfrage um höchstens ihre Zeit (seit 2.12.0).
    extra = settings.folder_seconds if settings.folders and not state else 0
    try:
        output, streams, had_errors = execute_ps(
            host,
            settings.username,
            settings.password,
            script,
            settings,
            connection_timeout=settings.timeout_seconds,
            read_timeout=settings.timeout_seconds + 30 + extra,
            operation_timeout=settings.timeout_seconds + extra,
        )
    except Exception as exc:
        return classify(exc)
    if not output.strip():
        messages = " ".join(str(record) for record in streams.error) if had_errors else ""
        lowered = messages.lower()
        reason = REASON_ACCESS if any(word in lowered for word in ACCESS_WORDS) else REASON_QUERY
        # Nur die erste Meldung: Die weiteren wiederholen meist dieselbe Ursache.
        first = str(streams.error[0]) if had_errors and streams.error else ""
        return Outcome(reason=reason, error=remote_text(first) or "Keine Ausgabe")
    try:
        payload = json.loads(output.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return Outcome(reason=REASON_QUERY, error="Ausgabe ist kein JSON")
    if not isinstance(payload, dict):
        return Outcome(reason=REASON_QUERY, error="Ausgabe ist kein Objekt")
    return Outcome(payload=payload)


SshQuery = Callable[[str, InventorySettings, HostKeys], Outcome]
Probe = Callable[[str, int], bool]


def ssh_query(host: str, settings: InventorySettings, host_keys: HostKeys) -> Outcome:
    """Linux-Server über SSH abfragen (seit 2.16.0, systems/linux.py)."""
    from .linux import ssh_query as run

    try:
        payload = run(
            host,
            username=settings.ssh_user,
            stored_key=settings.ssh_key,
            port=settings.ssh_port,
            timeout=settings.timeout_seconds,
            host_keys=host_keys,
        )
    except SshQueryError as exc:
        return Outcome(reason=_SSH_REASONS.get(exc.reason, REASON_QUERY), error=clean(str(exc)))
    except Exception as exc:
        return Outcome(reason=REASON_QUERY, error=f"Fehler bei der Abfrage ({type(exc).__name__})")
    return Outcome(payload=payload)


@dataclass(frozen=True)
class HostKey:
    host: str
    port: int
    fingerprint: str
    first_seen: datetime
    pending_fingerprint: str = ""
    pending_seen: datetime | None = None


def _fingerprint(line: str) -> str:
    try:
        import asyncssh

        return asyncssh.import_public_key(line).get_fingerprint()
    except Exception:
        return "unbekannt"


def _state(row) -> InventoryState:
    def stamp(value: str | None) -> datetime | None:
        return from_db_timestamp(value) if value else None

    return InventoryState(
        result=row["inv_result"],
        reason=row["inv_reason"],
        error=row["inv_error"],
        last_check_at=stamp(row["inv_last_check_at"]),
        last_success_at=stamp(row["inv_last_success_at"]),
        failing_since=stamp(row["inv_failing_since"]),
        paused_at=stamp(row["inv_paused_at"]),
    )


class InventoryService:
    """Abfrage der Systeme mit Inventarisierung „automatisch“, ein Lauf zur Zeit."""

    def __init__(
        self,
        database: Database,
        settings: InventorySettings,
        *,
        history_days: int = 365,
        query: Query | None = None,
        resolve: Callable[[str, int], list[str]] = resolve_host,
        ssh: SshQuery | None = None,
        probe: Probe | None = None,
        state_query: Query | None = None,
    ) -> None:
        self._db = database
        self.settings = settings
        self._history_days = history_days
        self._query = query or winrm_query
        # Kurzer Lauf (seit 3.2.0). Ein Test, der nur ``query`` ersetzt, bekommt ihn auch hier.
        self._state_query = state_query or query or partial(winrm_query, state=True)
        self._ssh = ssh or ssh_query
        self._probe = probe or port_open
        self._resolve = resolve
        self._repository = SystemRepository(database)
        # Eine Sperre je Datenbank, nicht je Objekt (seit 2.10.0): Das Speichern einer
        # Einstellung baut den Dienst neu, ein laufender Lauf des alten läuft weiter. Mit
        # eigener Sperre startete der neue daneben einen zweiten.
        self._lock = keep(database.path, "inventory.lock", threading.Lock)
        # Eigene Sperre: Der kurze Lauf soll „Jetzt abfragen“ und die Anzeige „Abfrage läuft“
        # nicht blockieren.
        self._state_lock = keep(database.path, "inventory.state.lock", threading.Lock)
        self._shared = keep(database.path, "inventory.state", dict)
        self._thread: threading.Thread | None = None
        self.after_store: Callable[[int, str], None] | None = None
        """Nach jeder gespeicherten Abfrage (voll oder kurz) mit Nummer und Name des Systems;
        seit 3.51.0 für den automatischen Start von Diensten (autostart.py)."""

    def _stored(self, system_id: int, name: str) -> None:
        if self.after_store is None:
            return
        try:
            self.after_store(system_id, name)
        except Exception:
            # Darf die Abfrage nie stören.
            logger.exception("Nacharbeit zur Abfrage %s abgebrochen", name)

    @property
    def running(self) -> bool:
        return self._lock.locked()

    def states(self) -> dict[int, InventoryState]:
        with self._db.connect() as conn:
            return {
                row["id"]: _state(row)
                for row in conn.execute(
                    "SELECT id, inv_result, inv_reason, inv_error, inv_last_check_at,"
                    " inv_last_success_at, inv_failing_since, inv_paused_at FROM systems"
                )
            }

    def due(self, now: datetime, *, force: bool = False) -> list[tuple[int, str]]:
        interval = timedelta(hours=self.settings.interval_hours)
        retry = timedelta(days=self.settings.retry_days)
        due: list[tuple[int, str]] = []
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT id, name, inv_last_check_at, inv_paused_at FROM systems"
                " WHERE inventory = ? ORDER BY id",
                (INVENTORY_AUTO,),
            ).fetchall()
        for row in rows:
            last = from_db_timestamp(row["inv_last_check_at"]) if row["inv_last_check_at"] else None
            if row["inv_paused_at"]:
                if force or (self.settings.retry_days and (last is None or last + retry <= now)):
                    due.append((row["id"], row["name"]))
                continue
            if force or last is None or last + interval - timedelta(minutes=5) <= now:
                due.append((row["id"], row["name"]))
        return due

    def state_due(self, now: datetime) -> list[tuple[int, str]]:
        """Server, deren kurzer Lauf fällig ist (seit 3.2.0).

        Nur „automatisch“, nicht pausiert und schon einmal voll abgefragt. Fällig, wenn weder
        ein kurzer Lauf noch eine volle Abfrage jünger ist als der eingestellte Abstand.
        """
        minutes = self.settings.state_minutes
        if not minutes:
            return []
        interval = timedelta(minutes=minutes) - timedelta(seconds=30)
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT id, name, inv_last_success_at, state_checked_at FROM systems"
                " WHERE inventory = ? AND inv_paused_at IS NULL"
                " AND inv_last_success_at IS NOT NULL ORDER BY id",
                (INVENTORY_AUTO,),
            ).fetchall()
        due: list[tuple[int, str]] = []
        for row in rows:
            last = max(
                from_db_timestamp(value)
                for value in (row["inv_last_success_at"], row["state_checked_at"])
                if value
            )
            if last + interval <= now:
                due.append((row["id"], row["name"]))
        return due

    def run_state_once(self, *, now: datetime | None = None) -> tuple[int, int]:
        """Ein kurzer Lauf über die fälligen Systeme; liefert (gelesen, fehlgeschlagen)."""
        if not self.settings.enabled or not self.settings.state_minutes:
            return 0, 0
        if not self._state_lock.acquire(blocking=False):
            return 0, 0
        try:
            moment = now or utc_now()
            due = self.state_due(moment)
            failed = 0
            with ThreadPoolExecutor(max_workers=max(1, self.settings.parallel)) as pool:
                for ok in pool.map(lambda item: self._check_state(item[0], item[1], moment), due):
                    failed += 0 if ok else 1
            if due:
                record_job(
                    self._db,
                    JOB_STATE,
                    ok=failed == 0,
                    summary=f"{len(due)} gelesen, {failed} fehlgeschlagen",
                )
            return len(due), failed
        finally:
            self._state_lock.release()

    def _check_state(self, system_id: int, name: str, now: datetime) -> bool:
        """Kurzer Lauf eines Systems. Ein Fehlschlag ändert den Stand der Inventarisierung nicht:

        „Abfrage gescheitert“, Pausieren und der Abstand der vollen Abfrage hängen weiter allein
        an der vollen Abfrage. Der Fehlschlag steht im Protokoll und in „Letzte Läufe“.
        """
        method = self.method(system_id, name)
        outcome = check_target(name, self.settings, self._resolve, method)
        if outcome is None:
            try:
                if method == METHOD_SSH:
                    outcome = self._ssh(name, self.settings, self)
                else:
                    outcome = self._state_query(name, self.settings)
            except Exception as exc:
                logger.warning("Kurzer Lauf %s: %s", name, type(exc).__name__)
                return False
        if not outcome.ok:
            logger.info(
                "Kurzer Lauf %s: %s", name, REASON_TITLES.get(outcome.reason, outcome.reason)
            )
            return False
        try:
            state = parse_state({**(outcome.payload or {}), "name": name})
        except ReportError as exc:
            logger.info("Kurzer Lauf %s: Daten ungültig (%s)", name, clean(str(exc)))
            return False
        # Wie bei der vollen Abfrage: Ist das System inzwischen gelöscht oder nicht mehr
        # „automatisch“, wird nichts gespeichert.
        if self._auto_name(system_id) is None:
            return False
        try:
            self._repository.store_state(state, system_id=system_id, now=now)
        except Exception as exc:
            logger.warning("Kurzer Lauf %s: %s", name, type(exc).__name__)
            return False
        self._stored(system_id, name)
        return True

    def check_one(self, system_id: int, *, now: datetime | None = None) -> InventoryState | None:
        """Fragt ein System sofort ab („Jetzt abfragen“), egal ob fällig.

        Nur Systeme auf „automatisch“: Bis 2.6.3 stellte die Abfrage (auch die nach einer
        Installation) „extern“ und „keine“ still auf „automatisch“ um.
        """
        name = self._auto_name(system_id)
        if name is None:
            return None
        with self._lock:
            self._check(system_id, name, now or utc_now())
        return self.states().get(system_id)

    def _auto_name(self, system_id: int) -> str | None:
        """Name des Systems, wenn es das Portal abfragen soll (Inventarisierung automatisch)."""
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT name FROM systems WHERE id = ? AND inventory = ?",
                (system_id, INVENTORY_AUTO),
            ).fetchone()
        return row["name"] if row is not None else None

    def checking(self, system_id: int) -> bool:
        """Wird dieses System gerade über „Jetzt abfragen“ abgefragt?"""
        return self._shared.get("checking") == system_id

    def start_one(
        self, system_id: int, on_done: Callable[[InventoryState | None], None] | None = None
    ) -> bool:
        """„Jetzt abfragen“ im Hintergrund (seit 2.4.1); False, wenn schon eine Abfrage läuft.

        Die Seite wartet nicht mehr auf den Server: Eine Abfrage über WinRM dauert je nach
        Server bis zur eingestellten Zeitgrenze. ``on_done`` bekommt das Ergebnis.
        """
        name = self._auto_name(system_id)
        if name is None or not self._lock.acquire(blocking=False):
            return False
        self._shared["checking"] = system_id

        def work() -> None:
            state: InventoryState | None = None
            try:
                self._check(system_id, name, utc_now())
                state = self.states().get(system_id)
            except Exception:
                logger.exception("Inventarisierung %s abgebrochen", name)
            finally:
                self._shared["checking"] = None
                self._lock.release()
            if on_done is not None:
                on_done(state)

        self._thread = threading.Thread(target=work, name="inventory-one", daemon=True)
        self._thread.start()
        return True

    def wait(self, timeout: float = 30.0) -> None:
        """Wartet auf das Ende von „Jetzt abfragen“ (Tests)."""
        if self._thread is not None:
            self._thread.join(timeout)

    def run_once(self, *, force: bool = False, now: datetime | None = None) -> tuple[int, int]:
        """Ein Lauf über die fälligen Systeme; liefert (abgefragt, fehlgeschlagen)."""
        if not self.settings.enabled:
            return 0, 0
        if not self._lock.acquire(blocking=False):
            return 0, 0
        try:
            return self._run_locked(force=force, now=now)
        finally:
            self._lock.release()

    def _run_locked(self, *, force: bool, now: datetime | None = None) -> tuple[int, int]:
        """Der Lauf selbst. Die Sperre hält der Aufrufer, und er gibt sie auch frei."""
        moment = now or utc_now()
        due = self.due(moment, force=force)
        failed = 0
        # Höchstens so viele zugleich wie eingestellt (INVENTORY_PARALLEL, seit 2.5.0).
        with ThreadPoolExecutor(max_workers=max(1, self.settings.parallel)) as pool:
            for ok in pool.map(lambda item: self._check(item[0], item[1], moment), due):
                failed += 0 if ok else 1
        if due:
            record_job(
                self._db,
                JOB_INVENTORY,
                ok=failed == 0,
                summary=f"{len(due)} abgefragt, {failed} fehlgeschlagen",
            )
        return len(due), failed

    def start_background(self, *, force: bool = False) -> bool:
        """Startet einen Lauf in einem eigenen Thread und kehrt sofort zurück. False, wenn schon
        eine Abfrage läuft.

        Die Sperre nimmt schon dieser Aufruf: So meldet ein zweiter Klick sicher „läuft schon“,
        auch bevor der Thread angelaufen ist. Der Thread gibt sie am Ende frei."""
        if not self._lock.acquire(blocking=False):
            return False
        try:
            threading.Thread(
                target=self._background, kwargs={"force": force}, name="inventory", daemon=True
            ).start()
        except BaseException:
            self._lock.release()
            raise
        return True

    def _background(self, *, force: bool) -> None:
        try:
            # Wie run_once(): Ohne Konto für die Abfrage tut der Lauf nichts.
            if self.settings.enabled:
                self._run_locked(force=force)
        except Exception as exc:  # Ein Fehler endet im Protokoll, nicht still im Thread.
            logger.error("Inventarisierung: Lauf von Hand (%s)", type(exc).__name__)
        finally:
            self._lock.release()

    def method(self, system_id: int, name: str) -> str:
        """Weg der Abfrage (seit 2.16.0): nach der gemeldeten Familie; ohne Meldung der
        eingerichtete Weg, bei beiden der Port, der antwortet (WinRM vor SSH)."""
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT os_family, report_count FROM systems WHERE id = ?", (system_id,)
            ).fetchone()
        family = row["os_family"] if row is not None and row["report_count"] else ""
        if family == "linux":
            return METHOD_SSH
        if family == "windows":
            return METHOD_WINRM
        winrm, ssh = self.settings.has_account, self.settings.has_ssh
        if ssh and not winrm:
            return METHOD_SSH
        winrm_closed = winrm and ssh and not self._probe(name, self.settings.port)
        if winrm_closed and self._probe(name, self.settings.ssh_port):
            return METHOD_SSH
        return METHOD_WINRM

    def known_host_key(self, host: str, port: int) -> str:
        """Der gemerkte Hostschlüssel als Zeile, "" beim ersten Kontakt."""
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT host_key FROM ssh_host_keys WHERE host = ? AND port = ?", (host, port)
            ).fetchone()
        return row["host_key"] if row else ""

    def check_host_key(self, host: str, port: int, line: str) -> str:
        """Hostschlüssel prüfen und beim ersten Mal merken; "" = vertraut, sonst der Grund."""
        if not line:
            return "Der Server nannte keinen Hostschlüssel"
        stamp = to_db_timestamp(utc_now())
        with self._db.transaction() as conn:
            row = conn.execute(
                "SELECT host_key FROM ssh_host_keys WHERE host = ? AND port = ?", (host, port)
            ).fetchone()
            if row is None:
                conn.execute(
                    "INSERT INTO ssh_host_keys (host, port, host_key, fingerprint, first_seen)"
                    " VALUES (?, ?, ?, ?, ?)",
                    (host, port, line, _fingerprint(line), stamp),
                )
                return ""
            if row["host_key"] == line:
                conn.execute(
                    "UPDATE ssh_host_keys SET pending_key = '', pending_fingerprint = '',"
                    " pending_seen = NULL WHERE host = ? AND port = ?",
                    (host, port),
                )
                return ""
            fingerprint = _fingerprint(line)
            conn.execute(
                "UPDATE ssh_host_keys SET pending_key = ?, pending_fingerprint = ?,"
                " pending_seen = ? WHERE host = ? AND port = ?",
                (line, fingerprint, stamp, host, port),
            )
        return f"Der Server zeigt einen anderen Hostschlüssel ({fingerprint}); nicht abgefragt"

    def host_key(self, host: str) -> HostKey | None:
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM ssh_host_keys WHERE host = ? AND port = ?",
                (host, self.settings.ssh_port),
            ).fetchone()
        if row is None:
            return None
        return HostKey(
            row["host"],
            row["port"],
            row["fingerprint"],
            from_db_timestamp(row["first_seen"]),
            row["pending_fingerprint"],
            from_db_timestamp(row["pending_seen"]) if row["pending_seen"] else None,
        )

    def accept_host_key(self, host: str) -> bool:
        """Den zuletzt gesehenen anderen Hostschlüssel annehmen (Admin)."""
        with self._db.transaction() as conn:
            cursor = conn.execute(
                "UPDATE ssh_host_keys SET host_key = pending_key,"
                " fingerprint = pending_fingerprint, first_seen = ?, pending_key = '',"
                " pending_fingerprint = '', pending_seen = NULL"
                " WHERE host = ? AND port = ? AND pending_key <> ''",
                (to_db_timestamp(utc_now()), host, self.settings.ssh_port),
            )
        return cursor.rowcount == 1

    def methods(self) -> dict[int, str]:
        with self._db.connect() as conn:
            return {
                row["id"]: row["inv_method"]
                for row in conn.execute("SELECT id, inv_method FROM systems WHERE inv_method <> ''")
            }

    def _check(self, system_id: int, name: str, now: datetime) -> bool:
        method = self.method(system_id, name)
        outcome = check_target(name, self.settings, self._resolve, method)
        if outcome is None:
            try:
                if method == METHOD_SSH:
                    outcome = self._ssh(name, self.settings, self)
                else:
                    outcome = self._query(name, self.settings)
            except Exception as exc:
                logger.warning("Inventarisierung %s: %s", name, type(exc).__name__)
                outcome = Outcome(reason=REASON_QUERY, error=f"Fehler ({type(exc).__name__})")
        with self._db.transaction() as conn:
            conn.execute("UPDATE systems SET inv_method = ? WHERE id = ?", (method, system_id))
        if outcome.ok:
            try:
                report = parse_report({**(outcome.payload or {}), "name": name})
            except ReportError as exc:
                outcome = Outcome(reason=REASON_QUERY, error=clean(f"Daten ungültig: {exc}"))
            else:
                missing = [
                    str(item) for item in (outcome.payload or {}).get("missing") or [] if item
                ]
                if missing:
                    # Erfolg, aber unvollständig: Dem Konto fehlen Rechte (docs/systeme.md), seit
                    # 1.36.0 für WMI, seit 2.15.0 auch Administratorrechte für Aufgaben,
                    # Systemprotokoll und IIS.
                    outcome = Outcome(
                        payload=outcome.payload,
                        error=clean("Ohne: " + ", ".join(missing) + " (nicht lesbar)"),
                    )
                # Der Name vom Beginn des Laufs kann überholt sein: Wurde das System inzwischen
                # umbenannt, gilt der neue Name; gibt es das System nicht mehr (gelöscht oder
                # nicht mehr „automatisch“), wird nichts gespeichert. Bis 2.6.3 drehte ein
                # laufender Lauf die Umbenennung zurück und legte Gelöschtes neu an.
                current = self._auto_name(system_id)
                if current is None:
                    return False
                if current != report.name:
                    report = replace(report, name=current)
                try:
                    self._repository.store_report(
                        report,
                        now=now,
                        history_days=self._history_days,
                        inventory=INVENTORY_AUTO,
                        system_id=system_id,
                    )
                except Exception as exc:
                    # Ein Fehler beim Speichern trifft dieses System, nicht den ganzen Lauf.
                    logger.warning("Inventarisierung %s: %s", name, type(exc).__name__)
                    outcome = Outcome(
                        reason=REASON_QUERY,
                        error=f"Daten nicht gespeichert ({type(exc).__name__})",
                    )
                else:
                    self._stored(system_id, current)
        self._record(system_id, outcome, now)
        if not outcome.ok:
            logger.info(
                "Inventarisierung %s: %s (%s)",
                name,
                REASON_TITLES.get(outcome.reason, outcome.reason),
                outcome.error,
            )
        return outcome.ok

    def _record(self, system_id: int, outcome: Outcome, now: datetime) -> None:
        stamp = to_db_timestamp(now)
        with self._db.transaction() as conn:
            row = conn.execute(
                "SELECT inv_failing_since, inv_paused_at FROM systems WHERE id = ?", (system_id,)
            ).fetchone()
            if row is None:
                return
            if outcome.ok:
                conn.execute(
                    "UPDATE systems SET inv_result = ?, inv_reason = '', inv_error = ?,"
                    " inv_last_check_at = ?, inv_last_success_at = ?, inv_failing_since = NULL,"
                    " inv_paused_at = NULL WHERE id = ?",
                    (RESULT_OK, outcome.error, stamp, stamp, system_id),
                )
                return
            failing = row["inv_failing_since"]
            paused = row["inv_paused_at"]
            if outcome.reason in SETTING_REASONS:
                failing, paused = None, None
            else:
                failing = failing or stamp
                limit = timedelta(days=self.settings.pause_after_days)
                if not paused and from_db_timestamp(failing) + limit <= now:
                    paused = stamp
            conn.execute(
                "UPDATE systems SET inv_result = ?, inv_reason = ?, inv_error = ?,"
                " inv_last_check_at = ?, inv_failing_since = ?, inv_paused_at = ? WHERE id = ?",
                (RESULT_FAILED, outcome.reason, outcome.error, stamp, failing, paused, system_id),
            )


async def run_state_scheduler(service: InventoryService) -> None:
    """Jede Minute die Systeme, deren kurzer Lauf fällig ist (seit 3.2.0)."""
    await run_periodic(JOB_STATE, service.run_state_once, interval=STATE_TICK_SECONDS, log=logger)


async def run_inventory_scheduler(service: InventoryService) -> None:
    """Alle 15 Minuten die fälligen Systeme; jedes selbst im eingestellten Abstand."""
    await run_periodic(JOB_INVENTORY, service.run_once, interval=SCHEDULER_TICK_SECONDS, log=logger)
