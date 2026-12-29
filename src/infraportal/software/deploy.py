"""Installation eines Produkts auf einem Server (Stufe 2, seit 2.2.0).

Ablauf: Der Benutzer gibt Konto und Passwort ein;
beides lebt nur im Speicher dieses Auftrags. Das Portal kopiert die Datei per SMB nach
``\\\\<server>\\C$\\Windows\\Temp``, startet sie per WinRM lokal auf dem Server mit einer
Zeitgrenze, löscht sie wieder und fragt den Server neu ab. Kein CredSSP, keine Delegation.

Das Passwort steht in keinem Log, keiner Tabelle und keiner Fehlermeldung: Fehler der
Bibliotheken werden auf einen Grund abgebildet (``smb_errors.reason``,
``integrations.winrm.client.classify``), nie als Rohtext weitergegeben.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import BinaryIO, Protocol

from ..audit import AuditLog
from ..db import Database, from_db_timestamp, inserted_id, to_db_timestamp, utc_now
from ..integrations.remote import REASON_AUTH
from ..integrations.smb import client as smb_client
from ..integrations.smb import errors as smb_errors
from ..integrations.winrm.client import classify, execute_ps
from ..integrations.winrm.powershell import ps_literal
from ..people import names
from ..systems.config import InventorySettings
from .config import SoftwareSettings, is_unc
from .installer import KIND_INNO, KIND_MSI, KIND_NSIS
from .maintenance import Maintenance
from .repository import InstallerFile, Product, SoftwareRepository
from .scanner import LocalSource, SmbSource, SourceError
from .windows import MAX_WAIT

logger = logging.getLogger(__name__)

DEFAULT_ARGS = {
    KIND_MSI: "/qn /norestart",
    KIND_NSIS: "/S",
    KIND_INNO: "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /SP-",
}
"""Parameter für die stille Installation je Art; andere Arten brauchen eigene Parameter."""
MAX_ARGS = 500
MSI_REBOOT_STARTED = 1641
"""Das Paket hat den Neustart selbst ausgelöst."""
MSI_REBOOT_CODES = frozenset({MSI_REBOOT_STARTED, 3010})
_CHUNK = 1024 * 1024

STATE_QUEUED = "queued"
STATE_RUNNING = "running"
STATE_OK = "ok"
STATE_REBOOT = "reboot"
STATE_FAILED = "failed"
STATE_SKIPPED = "skipped"
STATE_STARTED = "started"
"""Angestoßen, das Ende steht aus (seit 3.59.0, Updates über den SCCM-Client): Der Client
arbeitet nach der Zeitgrenze weiter oder wartet selbst auf etwas."""
ACTIVE_STATES = (STATE_QUEUED, STATE_RUNNING)
# Zeitpunkt des Starts (seit 3.45.0, Installationsfenster).
SCHEDULE_WINDOW = "window"
SCHEDULE_AT = "at"
SCHEDULE_NOW = "now"
SCHEDULE_TITLES = {
    SCHEDULE_WINDOW: "im nächsten Fenster",
    SCHEDULE_AT: "zum gewählten Zeitpunkt",
    SCHEDULE_NOW: "sofort",
}
STATE_TITLES = {
    STATE_QUEUED: "wartet",
    STATE_RUNNING: "läuft",
    STATE_OK: "installiert",
    STATE_REBOOT: "installiert, Neustart ausstehend",
    STATE_FAILED: "fehlgeschlagen",
    STATE_SKIPPED: "nicht gestartet",
    STATE_STARTED: "angestoßen, noch nicht abgeschlossen",
}


class DeployError(Exception):
    """Fehler mit einem Text, der gezeigt werden darf (ohne Zugangsdaten)."""

    def __init__(self, message: str, *, auth: bool = False) -> None:
        super().__init__(message)
        self.auth = auth
        """Der Server hat die Anmeldung abgewiesen; dasselbe Konto scheitert auch anderswo."""


def effective_args(product_args: str, kind: str) -> str | None:
    """Parameter des Produkts, sonst die Vorgabe der Art; None, wenn es keine gibt."""
    return product_args.strip() or DEFAULT_ARGS.get(kind)


def check_args(raw: str) -> str:
    """Parameter aus dem Formular: eine Zeile, begrenzte Länge."""
    text = raw.strip()
    if len(text) > MAX_ARGS:
        raise ValueError(f"Höchstens {MAX_ARGS} Zeichen.")
    if any(ord(char) < 32 for char in text):
        raise ValueError("Keine Zeilenumbrüche oder Steuerzeichen.")
    return text


def command(kind: str, path: str, args: str, log: str) -> tuple[str, str]:
    """Programm und Argumente auf dem Server. MSI läuft über msiexec mit ausführlichem Log."""
    if kind == KIND_MSI:
        return "msiexec.exe", f'/i "{path}" {args} /l*v "{log}"'
    return path, args


def result_state(kind: str, exit_code: int) -> str:
    if exit_code == 0:
        return STATE_OK
    if kind == KIND_MSI and exit_code in MSI_REBOOT_CODES:
        return STATE_REBOOT
    return STATE_FAILED


def run_script(program: str, arguments: str, timeout_seconds: int) -> str:
    """PowerShell, das das Programm startet, wartet und den Rückgabecode ausgibt."""
    start = f"Start-Process -FilePath {ps_literal(program)} -PassThru -WindowStyle Hidden"
    if arguments:
        start += f" -ArgumentList {ps_literal(arguments)}"
    return (
        "$ErrorActionPreference = 'Stop'\n"
        f"$p = {start}\n"
        "$null = $p.Handle\n"  # sonst ist ExitCode nach dem Warten leer
        f"if ($p.WaitForExit({timeout_seconds * 1000})) {{ 'EXIT ' + $p.ExitCode }}"
        # Seit 3.45.0 der ganze Prozessbaum: Kill() beendete nur den Startprozess,
        # ein Setup, das ein zweites Programm startet, lief weiter. Kill($true) gibt es unter
        # Windows PowerShell 5.1 nicht, taskkill /T schon.
        " else { try { $null = & taskkill.exe /PID $p.Id /T /F 2>&1 } catch {};"
        " try { $p.Kill() } catch {}; 'TIMEOUT' }\n"
    )


class Target(Protocol):
    """Ein Server, auf den kopiert und auf dem gestartet wird."""

    def copy(self, source: BinaryIO, name: str) -> tuple[str, str]:
        """Kopiert nach Temp; liefert den Pfad auf dem Server und die SHA-256 der Kopie."""
        ...

    def run(self, program: str, arguments: str, timeout_seconds: int) -> int | None:
        """Rückgabecode, None bei überschrittener Zeitgrenze."""
        ...

    def script(self, text: str, timeout_seconds: int) -> list[str]:
        """Führt PowerShell auf dem Server aus und liefert die Zeilen der Ausgabe (seit
        3.59.0, Updates über den SCCM-Client)."""
        ...

    def remove(self, name: str) -> None: ...

    def close(self) -> None: ...


class WindowsTarget:
    """Kopie über die Freigabe ``C$``, Start über WinRM, beides mit dem eingegebenen Konto."""

    def __init__(
        self, host: str, username: str, password: str, winrm: InventorySettings, timeout: int
    ) -> None:
        self._host = host
        self._username = username
        self._password = password
        self._winrm = winrm
        self._timeout = timeout
        self._cache: dict = {}
        self._registered = False

    def _smb(self) -> dict:
        return {
            "username": smb_errors.qualified(self._username, self._host),
            "password": self._password,
            "require_signing": True,
            "connection_timeout": self._timeout,
            "connection_cache": self._cache,
        }

    def _unc(self, name: str) -> str:
        return f"\\\\{self._host}\\C$\\Windows\\Temp\\{name}"

    def copy(self, source: BinaryIO, name: str) -> tuple[str, str]:
        import smbclient

        try:
            # Frist ohne Fortschritt: smbprotocol wartet beim Anmelden und
            # Schreiben sonst ohne Grenze auf den Server.
            with smb_client.Deadline(
                smb_client.deadline_seconds(self._timeout), self._cache
            ) as deadline:
                if not self._registered:
                    smbclient.register_session(self._host, **self._smb())
                    self._registered = True
                digest = hashlib.sha256()
                with smbclient.open_file(self._unc(name), mode="wb", **self._smb()) as handle:
                    while chunk := source.read(_CHUNK):
                        deadline.progress()
                        digest.update(chunk)
                        handle.write(chunk)
                        deadline.progress()
        except Exception as exc:
            if isinstance(exc, smb_errors.DeadlineExceeded):
                self._registered = False
            reason = smb_errors.reason(exc)
            hint = ""
            if "Authentication" in reason or "LogonFailure" in reason or "LOGON_FAILURE" in reason:
                hint = (
                    ": Anmeldung abgewiesen. Konto und Passwort prüfen; ein lokales Konto braucht"
                    " den Servernamen davor (SERVERNAME\\benutzer)"
                )
            raise DeployError(
                f"Kopie nach C$ auf {self._host} fehlgeschlagen ({reason}){hint}", auth=bool(hint)
            ) from None
        return f"C:\\Windows\\Temp\\{name}", digest.hexdigest()

    def run(self, program: str, arguments: str, timeout_seconds: int) -> int | None:
        output, had_errors = self._execute(
            run_script(program, arguments, timeout_seconds), timeout_seconds
        )
        last = output.strip().splitlines()[-1].strip() if output.strip() else ""
        if last == "TIMEOUT":
            return None
        if last.startswith("EXIT ") and last[5:].lstrip("-").isdigit():
            return int(last[5:])
        hint = "Fehler beim Start des Programms" if had_errors else "keine Ausgabe"
        raise DeployError(f"Der Server hat keinen Rückgabecode geliefert ({hint}).")

    def script(self, text: str, timeout_seconds: int) -> list[str]:
        output, _had_errors = self._execute(text, timeout_seconds)
        return [line.strip() for line in output.splitlines() if line.strip()]

    def _execute(self, script: str, timeout_seconds: int) -> tuple[str, bool]:
        """PowerShell über WinRM mit dem eingegebenen Konto; Ausgabe und ob es Fehler gab."""
        try:
            output, _streams, had_errors = execute_ps(
                self._host,
                self._username,
                self._password,
                script,
                self._winrm,
                connection_timeout=self._timeout,
                read_timeout=timeout_seconds + 60,
                operation_timeout=min(timeout_seconds + 30, 4000),
            )
        except Exception as exc:
            outcome = classify(exc)
            raise DeployError(
                f"Start über WinRM fehlgeschlagen: {outcome.error}",
                auth=outcome.reason == REASON_AUTH,
            ) from None
        return output, bool(had_errors)

    def remove(self, name: str) -> None:
        import smbclient

        with contextlib.suppress(Exception):
            smbclient.remove(self._unc(name), **self._smb())

    def close(self) -> None:
        import smbclient

        with contextlib.suppress(Exception):
            smbclient.reset_connection_cache(connection_cache=self._cache)


@dataclass(frozen=True)
class JobFields:
    """Was installiert wird, wie es im Auftrag steht: eine Datei eines Produkts oder (seit
    3.59.0) ein Update über den SCCM-Client."""

    product_id: int | None
    product: str
    file_name: str
    version: str
    kind: str
    arguments: str


RunOne = Callable[[int, int, str, str], bool]
"""Führt einen Auftrag aus (Nummer, Nummer und Name des Servers, Passwort); True, wenn der
Server die Anmeldung abgewiesen hat."""


@dataclass(frozen=True)
class Job:
    id: int
    product_id: int | None
    product: str
    file_name: str
    version: str
    kind: str
    arguments: str
    system_id: int | None
    system: str
    actor: str
    account: str
    state: str
    exit_code: int | None
    message: str
    version_before: str
    version_after: str
    started_at: datetime
    finished_at: datetime | None
    batch_id: int | None = None
    """Aufträge, die zusammen gestartet wurden, tragen dieselbe Nummer."""
    not_before: datetime | None = None
    """Frühester Start (seit 3.45.0); None = sofort."""
    schedule: str = SCHEDULE_NOW

    @property
    def planned(self) -> datetime | None:
        """Geplanter Start eines wartenden Auftrags, solange er in der Zukunft liegt."""
        if self.state != STATE_QUEUED or self.not_before is None:
            return None
        return self.not_before if self.not_before > utc_now() else None

    @property
    def title(self) -> str:
        return STATE_TITLES.get(self.state, self.state)

    @property
    def running(self) -> bool:
        return self.state in ACTIVE_STATES


class JobStore:
    def __init__(self, database: Database) -> None:
        self._db = database

    @staticmethod
    def _job(r) -> Job:
        return Job(
            id=r["id"],
            product_id=r["product_id"],
            product=r["product_name"],
            file_name=r["file_name"],
            version=r["version"],
            kind=r["kind"],
            arguments=r["arguments"],
            system_id=r["system_id"],
            system=r["system_name"],
            actor=r["actor"],
            account=r["account"],
            state=r["state"],
            exit_code=r["exit_code"],
            message=r["message"],
            version_before=r["version_before"],
            version_after=r["version_after"],
            started_at=from_db_timestamp(r["started_at"]),
            finished_at=from_db_timestamp(r["finished_at"]) if r["finished_at"] else None,
            batch_id=r["batch_id"],
            not_before=from_db_timestamp(r["not_before"]) if r["not_before"] else None,
            schedule=r["schedule"],
        )

    def enqueue_fields(
        self,
        fields: JobFields,
        systems: list[tuple[int, str, str, datetime | None]],
        actor: str,
        account: str,
        schedule: str = SCHEDULE_NOW,
    ) -> tuple[list[int], list[str]]:
        """Legt je Server (Nummer, Name, bisherige Version, frühester Start) einen wartenden
        Auftrag an.

        Liefert die Nummern der Aufträge und die Namen der Server, auf denen schon ein Auftrag
        wartet oder läuft; gibt es solche, wird nichts angelegt.
        """
        now = to_db_timestamp(utc_now())
        with self._db.transaction() as conn:
            busy = [
                name
                for system_id, name, _, _ in systems
                if conn.execute(
                    "SELECT 1 FROM software_jobs WHERE system_id = ? AND state IN (?, ?)",
                    (system_id, *ACTIVE_STATES),
                ).fetchone()
            ]
            if busy:
                return [], busy
            ids: list[int] = []
            for system_id, name, before, not_before in systems:
                cursor = conn.execute(
                    "INSERT INTO software_jobs (product_id, product_name, file_name, version,"
                    " kind, arguments, system_id, system_name, actor, account, state,"
                    " version_before, started_at, batch_id, not_before, schedule)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        fields.product_id,
                        fields.product,
                        fields.file_name,
                        fields.version,
                        fields.kind,
                        fields.arguments,
                        system_id,
                        name,
                        actor,
                        account,
                        STATE_QUEUED,
                        before,
                        now,
                        ids[0] if ids else None,
                        to_db_timestamp(not_before) if not_before else None,
                        schedule,
                    ),
                )
                ids.append(inserted_id(cursor))
            conn.execute("UPDATE software_jobs SET batch_id = ? WHERE id = ?", (ids[0], ids[0]))
            return ids, []

    def begin(self, job_id: int) -> bool:
        """Setzt einen wartenden Auftrag auf „läuft“; False, wenn er nicht mehr wartet."""
        with self._db.transaction() as conn:
            cursor = conn.execute(
                "UPDATE software_jobs SET state = ?, started_at = ? WHERE id = ? AND state = ?",
                (STATE_RUNNING, to_db_timestamp(utc_now()), job_id, STATE_QUEUED),
            )
        return cursor.rowcount == 1

    def skip(self, job_ids: list[int], message: str) -> None:
        """Wartende Aufträge, die nicht mehr starten."""
        with self._db.transaction() as conn:
            for job_id in job_ids:
                conn.execute(
                    "UPDATE software_jobs SET state = ?, message = ?, finished_at = ?"
                    " WHERE id = ? AND state = ?",
                    (
                        STATE_SKIPPED,
                        message[:500],
                        to_db_timestamp(utc_now()),
                        job_id,
                        STATE_QUEUED,
                    ),
                )

    def queued(self, job_id: int) -> bool:
        with self._db.connect() as conn:
            row = conn.execute("SELECT state FROM software_jobs WHERE id = ?", (job_id,)).fetchone()
        return bool(row and row["state"] == STATE_QUEUED)

    def postpone(self, job_id: int, not_before: datetime) -> None:
        """Neuer frühester Start, wenn das Fenster beim Start schon zu war (seit 3.45.0)."""
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE software_jobs SET not_before = ? WHERE id = ? AND state = ?",
                (to_db_timestamp(not_before), job_id, STATE_QUEUED),
            )

    def batch(self, batch_id: int) -> list[Job]:
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM software_jobs WHERE batch_id = ? ORDER BY id", (batch_id,)
            ).fetchall()
        return [self._job(r) for r in rows]

    def finish(
        self, job_id: int, state: str, message: str, exit_code: int | None, version_after: str
    ) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE software_jobs SET state = ?, message = ?, exit_code = ?,"
                " version_after = ?, finished_at = ? WHERE id = ?",
                (
                    state,
                    message[:500],
                    exit_code,
                    version_after,
                    to_db_timestamp(utc_now()),
                    job_id,
                ),
            )

    def get(self, job_id: int) -> Job | None:
        with self._db.connect() as conn:
            row = conn.execute("SELECT * FROM software_jobs WHERE id = ?", (job_id,)).fetchone()
        return self._job(row) if row else None

    def succeeded(
        self, *, product_id: int | None = None, version: str = "", update: str = ""
    ) -> dict[int, datetime]:
        """Server mit gelungener Installation einer Version eines Produkts oder eines Updates
        (``KB…``) und deren jüngster Zeitpunkt."""
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT system_id, MAX(finished_at) AS at FROM software_jobs"
                " WHERE system_id IS NOT NULL AND finished_at IS NOT NULL AND state IN (?, ?)"
                " AND ((product_id = ? AND version = ?) OR (kind = 'sccm-update' AND"
                " product_name = ? AND ? <> '')) GROUP BY system_id",
                (STATE_OK, STATE_REBOOT, product_id, version, update, update),
            ).fetchall()
        return {r["system_id"]: from_db_timestamp(r["at"]) for r in rows}

    def recent(self, limit: int = 200) -> list[Job]:
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM software_jobs ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [self._job(r) for r in rows]

    def abandon_running(self) -> int:
        """Aufträge, die ein Neustart des Portals unterbrochen hat, beenden: laufende als
        fehlgeschlagen mit unbekanntem Ergebnis, wartende als nicht gestartet."""
        now = to_db_timestamp(utc_now())
        with self._db.transaction() as conn:
            running = conn.execute(
                "UPDATE software_jobs SET state = ?, message = ?, finished_at = ? WHERE state = ?",
                (
                    STATE_FAILED,
                    "Das Portal wurde während der Installation neu gestartet; das Ergebnis"
                    " ist unbekannt.",
                    now,
                    STATE_RUNNING,
                ),
            ).rowcount
            queued = conn.execute(
                "UPDATE software_jobs SET state = ?, message = ?, finished_at = ? WHERE state = ?",
                (
                    STATE_SKIPPED,
                    "Das Portal wurde vor dem Start neu gestartet; das Passwort lebte nur im"
                    " Speicher und ist verworfen. Bitte neu starten.",
                    now,
                    STATE_QUEUED,
                ),
            ).rowcount
            return running + queued


TargetFactory = Callable[[str, str, str], Target]

_WAKE: dict[int, threading.Event] = {}
"""Weckt den wartenden Lauf eines Auftrags (seit 3.45.0). Im Modul statt im Installer: Das
Speichern einer Einstellung baut die Anwendung samt Installer neu, der Lauf lebt weiter."""


class Installer:
    """Startet Installationen im Hintergrund, eine je Server."""

    def __init__(
        self,
        database: Database,
        software: SoftwareSettings,
        winrm: InventorySettings,
        *,
        audit: AuditLog | None = None,
        requery: Callable[[int], object] | None = None,
        maintenance: Maintenance | None = None,
    ) -> None:
        self._repository = SoftwareRepository(database)
        self._name = names(database).text
        self._software = software
        self._winrm = winrm
        self._audit = audit
        self.jobs = JobStore(database)
        self.requery = requery
        """Fragt den Server nach der Installation neu ab (Inventarisierung), falls gesetzt."""
        self.maintenance = maintenance
        """Schaltet während einer Installation die Alarme des Servers stumm, falls gesetzt."""
        self.target_factory: TargetFactory = self._windows_target
        self._threads: dict[int, threading.Thread] = {}
        self.clock: Callable[[], datetime] = utc_now
        self.wait_step = 60.0
        """Höchstens so viele Sekunden schläft ein wartender Lauf am Stück (Tests: kürzer)."""

    def _windows_target(self, host: str, username: str, password: str) -> Target:
        return WindowsTarget(host, username, password, self._winrm, self._software.timeout_seconds)

    @contextlib.contextmanager
    def _open(self, product: Product, file: InstallerFile) -> Iterator[BinaryIO]:
        """Die Installationsdatei aus dem Ordner des Produkts, mit dem Lesekonto."""
        source = SmbSource(self._software) if is_unc(product.folder) else LocalSource()
        try:
            with source.open(product.folder, file.file_name) as handle:
                yield handle
        finally:
            if isinstance(source, SmbSource):
                source.close()

    def installed_version(self, product: Product, system_id: int) -> str:
        found = [
            i.entry.version
            for i in self._repository.installations(product)
            if i.entry.system_id == system_id
        ]
        return found[0] if found else ""

    def start(
        self,
        product: Product,
        file: InstallerFile,
        arguments: str,
        systems: list[tuple[int, str]],
        *,
        actor: str,
        ip: str,
        account: str,
        password: str,
        on_queued: Callable[[], None] | None = None,
        schedule: str = SCHEDULE_NOW,
        not_before: list[datetime | None] | None = None,
        recheck: Callable[[int, datetime], datetime | None] | None = None,
    ) -> tuple[list[int], list[str]]:
        """Legt je Server einen Auftrag an und arbeitet sie nacheinander ab.

        Seit 3.45.0 mit frühestem Start je Server (``not_before``, gleich lang wie ``systems``).
        ``recheck(system_id, jetzt)`` nennt beim Start den nächsten erlaubten Zeitpunkt, wenn
        das Fenster inzwischen zu ist (None = jetzt erlaubt). Gewartet wird höchstens
        ``MAX_WAIT`` ab dem Anlegen; das Passwort bleibt so lange im Speicher.

        Liefert die Nummern der Aufträge; stattdessen die Namen der Server, auf denen schon
        eine Installation wartet oder läuft (dann startet nichts).

        ``on_queued`` läuft, wenn die Aufträge angelegt sind und bevor die Arbeit beginnt (seit
        3.39.2): Der Eintrag „Software-Installation starten“ steht so immer vor „beendet“. Bis
        dahin schrieb ihn die Route nach dem Start, und eine schnelle Installation war vorher
        fertig.
        """
        fields = JobFields(
            product.id, product.name, file.file_name, file.version, file.kind, arguments
        )

        def run_one(job_id: int, system_id: int, system: str, secret: str) -> bool:
            return self._run_one(
                job_id, product, file, arguments, system_id, system, actor, ip, account, secret
            )

        return self.start_jobs(
            fields,
            systems,
            run_one,
            before=lambda system_id: self.installed_version(product, system_id),
            actor=actor,
            account=account,
            password=password,
            on_queued=on_queued,
            schedule=schedule,
            not_before=not_before,
            recheck=recheck,
            quiet=True,
        )

    def start_jobs(
        self,
        fields: JobFields,
        systems: list[tuple[int, str]],
        run_one: RunOne,
        *,
        actor: str,
        account: str,
        password: str,
        before: Callable[[int], str] | None = None,
        on_queued: Callable[[], None] | None = None,
        schedule: str = SCHEDULE_NOW,
        not_before: list[datetime | None] | None = None,
        recheck: Callable[[int, datetime], datetime | None] | None = None,
        quiet: bool = False,
    ) -> tuple[list[int], list[str]]:
        """Aufträge anlegen und im Hintergrund nacheinander ausführen: Warten auf Fenster,
        Abbrechen und die Sperre „ein Auftrag je Server“ gelten für jede Art (seit 3.59.0
        auch für Updates über den SCCM-Client, ``patchdeploy``). Mit ``quiet`` sind die Alarme
        des Servers währenddessen stumm, wenn die Einstellung es will."""
        starts = list(not_before) if not_before is not None else [None] * len(systems)
        if len(starts) != len(systems):
            raise ValueError("not_before braucht einen Eintrag je Server")
        # Wer zuerst darf, kommt zuerst dran; bei gleichem Zeitpunkt die gewählte Reihenfolge.
        order = sorted(range(len(systems)), key=lambda i: (starts[i] is not None, starts[i] or 0))
        systems = [systems[i] for i in order]
        starts = [starts[i] for i in order]
        planned = [
            (system_id, name, before(system_id) if before is not None else "", start)
            for (system_id, name), start in zip(systems, starts, strict=True)
        ]
        job_ids, busy = self.jobs.enqueue_fields(fields, planned, actor, account, schedule)
        if busy:
            return [], busy
        maintenance = self.maintenance if quiet else None
        if maintenance is not None:
            start_one, what = run_one, f"{fields.product} {fields.version}".strip()

            def run_quiet(job_id: int, system_id: int, system: str, secret: str) -> bool:
                maintenance.begin(job_id, system, what, actor)
                return start_one(job_id, system_id, system, secret)

            run_one = run_quiet

        wake = threading.Event()
        deadline = self.clock() + MAX_WAIT
        thread = threading.Thread(
            target=self._run_all,
            args=(job_ids, systems, run_one, password),
            kwargs={
                "starts": starts,
                "recheck": recheck,
                "deadline": deadline,
                "wake": wake,
            },
            name=f"software-install-{job_ids[0]}",
            daemon=True,
        )
        for job_id in job_ids:
            self._threads[job_id] = thread
            _WAKE[job_id] = wake
        if on_queued is not None:
            on_queued()
        thread.start()
        return job_ids, []

    def cancel(self, job_ids: list[int], actor: str) -> int:
        """Bricht wartende Aufträge ab (seit 3.45.0); laufende laufen zu Ende. Weckt den Lauf,
        damit er endet und das Passwort freigibt, wenn nichts mehr wartet."""
        waiting = [job_id for job_id in job_ids if self.jobs.queued(job_id)]
        self.jobs.skip(waiting, f"Abgebrochen von {self._name(actor)}.")
        for job_id in waiting:
            event = _WAKE.get(job_id)
            if event is not None:
                event.set()
        return len(waiting)

    @property
    def install_timeout_minutes(self) -> int:
        return self._software.install_timeout_minutes

    def record(self, actor: str, ip: str, action: str, summary: str, outcome: str) -> None:
        """Eintrag im Änderungsprotokoll, wenn es eines gibt."""
        if self._audit is not None:
            self._audit.record(actor, ip, action, target=summary, outcome=outcome)

    def wait(self, job_id: int, timeout: float = 30.0) -> None:
        """Wartet auf das Ende eines Auftrags und aller mit ihm gestarteten (Tests)."""
        thread = self._threads.get(job_id)
        if thread is not None:
            thread.join(timeout)

    def _run_all(
        self,
        job_ids: list[int],
        systems: list[tuple[int, str]],
        run_one: RunOne,
        password: str,
        *,
        starts: list[datetime | None] | None = None,
        recheck: Callable[[int, datetime], datetime | None] | None = None,
        deadline: datetime | None = None,
        wake: threading.Event | None = None,
    ) -> None:
        """Ein Server nach dem anderen. Ein Fehlschlag hält die übrigen nicht auf, außer der
        Server weist die Anmeldung ab: Dasselbe Konto scheitert dann überall und zählt nur auf
        die Kontosperre."""
        try:
            for index, (job_id, (system_id, system)) in enumerate(
                zip(job_ids, systems, strict=True)
            ):
                start = starts[index] if starts else None
                if not self._wait_until(job_id, system_id, start, recheck, deadline, wake):
                    continue
                try:
                    rejected = run_one(job_id, system_id, system, password)
                except Exception as exc:
                    # Fehler außerhalb der Installation selbst (Datenbank gesperrt beim
                    # Abschluss): Der Auftrag bleibt nicht auf „läuft“ und hält die übrigen
                    # nicht auf. Nie die Rohmeldung, siehe _run_one.
                    logger.error(
                        "Installation %d: Abschluss gescheitert (%s)", job_id, type(exc).__name__
                    )
                    rejected = False
                    try:
                        self.jobs.finish(
                            job_id,
                            STATE_FAILED,
                            f"Unerwarteter Fehler ({type(exc).__name__})",
                            None,
                            "",
                        )
                    except Exception:
                        logger.exception("Installation %d: Zustand nicht gespeichert", job_id)
                if rejected:
                    rest = job_ids[index + 1 :]
                    self.jobs.skip(
                        rest, f"Nicht gestartet: {system} hat die Anmeldung des Kontos abgewiesen."
                    )
                    break
        finally:
            del password
            for job_id in job_ids:
                self._threads.pop(job_id, None)
                _WAKE.pop(job_id, None)

    def _wait_until(
        self,
        job_id: int,
        system_id: int,
        start: datetime | None,
        recheck: Callable[[int, datetime], datetime | None] | None,
        deadline: datetime | None,
        wake: threading.Event | None,
    ) -> bool:
        """Wartet bis zum Start eines Auftrags; False, wenn er nicht mehr starten soll
        (abgebrochen oder kein Fenster innerhalb von ``MAX_WAIT``)."""
        due = start
        while True:
            if not self.jobs.queued(job_id):
                return False
            now = self.clock()
            if due is not None and now < due:
                seconds = min((due - now).total_seconds(), self.wait_step)
                if wake is not None:
                    wake.wait(seconds)
                    wake.clear()
                else:
                    threading.Event().wait(seconds)
                continue
            later = recheck(system_id, now) if recheck is not None else None
            if later is None or later <= now:
                return True
            if deadline is not None and later > deadline:
                hours = int(MAX_WAIT / timedelta(hours=1))
                self.jobs.skip(
                    [job_id],
                    f"Nicht gestartet: Das Fenster öffnet nicht innerhalb von {hours} Stunden"
                    " nach dem Auftrag; das Passwort ist verworfen.",
                )
                return False
            self.jobs.postpone(job_id, later)
            due = later

    def _run_one(
        self,
        job_id: int,
        product: Product,
        file: InstallerFile,
        arguments: str,
        system_id: int,
        system: str,
        actor: str,
        ip: str,
        account: str,
        password: str,
    ) -> bool:
        """Führt einen Auftrag aus; True, wenn der Server die Anmeldung abgewiesen hat."""
        if not self.jobs.begin(job_id):
            # Nicht mehr „wartet“ (inzwischen abgebrochen oder schon gelaufen): nicht starten.
            return False
        state, message, exit_code, rejected = STATE_FAILED, "", None, False
        remote_name = f"portal-install-{job_id}-{file.file_name}"
        target: Target | None = None
        try:
            target = self.target_factory(system, account, password)
            try:
                with self._open(product, file) as handle:
                    path, digest = target.copy(handle, remote_name)
            except SourceError as exc:
                raise DeployError(f"Installationsdatei nicht lesbar: {exc}") from None
            if file.sha256 and digest.casefold() != file.sha256.casefold():
                raise DeployError(
                    "Die Datei im Ordner hat sich seit dem Einlesen geändert; bitte den Ordner"
                    " neu einlesen."
                )
            program, argument_text = command(
                file.kind, path, arguments, f"C:\\Windows\\Temp\\portal-install-{job_id}.log"
            )
            timeout = self._software.install_timeout_minutes * 60
            exit_code = target.run(program, argument_text, timeout)
            if exit_code is None:
                minutes = self._software.install_timeout_minutes
                message = (
                    f"Zeitgrenze von {minutes} Minuten überschritten; das Programm wurde beendet."
                )
            else:
                state = result_state(file.kind, exit_code)
                message = f"Rückgabecode {exit_code}"
        except DeployError as exc:
            message = str(exc)
            rejected = exc.auth
        except Exception as exc:  # nie die Rohmeldung: sie kann Zugangsdaten wiederholen
            logger.error("Installation %d: unerwarteter Fehler (%s)", job_id, type(exc).__name__)
            message = f"Unerwarteter Fehler ({type(exc).__name__})"
        finally:
            if target is not None:
                target.remove(remote_name)
                target.close()
        after = ""
        if state != STATE_FAILED:
            if self.requery is not None:
                try:
                    self.requery(system_id)
                except Exception as exc:
                    logger.warning(
                        "Neuabfrage nach Installation %d: %s", job_id, type(exc).__name__
                    )
            after = self.installed_version(product, system_id)
        if exit_code == MSI_REBOOT_STARTED and self.maintenance is not None:
            self.maintenance.restarting(job_id)
        self.jobs.finish(job_id, state, message, exit_code, after)
        outcome = "ok" if state != STATE_FAILED else "fehlgeschlagen"
        summary = f"{product.name} {file.version} auf {system}: {STATE_TITLES[state]}, {message}"
        logger.info("Installation %d von %s: %s", job_id, actor, summary)
        if self._audit is not None:
            self._audit.record(
                actor, ip, "Software-Installation beendet", target=summary, outcome=outcome
            )
        return rejected
