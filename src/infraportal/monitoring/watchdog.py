"""Wächter der Dienste des Bündels unter Windows (seit 4.13.0).

Unter Windows laufen Prometheus, Alertmanager, Blackbox Exporter und Grafana als Aufgaben der
Aufgabenplanung. Endet eines der Programme, startet seine Aufgabe nicht von selbst neu: Die
Aufgaben starten nur beim Hochfahren und durch ``install.ps1``. Der Wächter prüft jede Minute, ob
die Programme auf ihrem Port lauschen, und startet die Aufgabe eines ausgefallenen Programms neu.

- Nur unter Windows, nur mit eingerichtetem Bündel, abschaltbar (``MONITORING_WATCHDOG``). Unter
  Docker sind die Dienste eigene Container mit eigener Neustart-Regel; dort läuft er nicht.
- Ausgefallen heißt: Auf dem Port lauscht bei zwei Prüfungen hintereinander niemand. Ein Programm,
  das lauscht, aber langsam oder mit Fehler antwortet (Prometheus liest nach dem Start sein
  Protokoll ein), fasst der Wächter nicht an: Eine laufende Aufgabe startet die Aufgabenplanung
  ohnehin kein zweites Mal.
- In den ersten Minuten nach dem Start des Portals tut er nichts: Beim Hochfahren starten alle
  Aufgaben zugleich, und ``install.ps1`` hält die Dienste während eines Updates selbst an und
  startet sie erst nach dem Portal.
- Höchstens ein Startversuch je Dienst in fünf Minuten, höchstens drei hintereinander. Danach
  steht die Meldung auf der Seite „Zustand“, bis der Dienst wieder antwortet.
- Gestartet wird mit ``schtasks.exe /Run`` ohne Shell und nur für die festen Namen aus
  ``SERVICES``. Das Recht dazu gibt ``install.ps1`` dem Konto des Portals je Aufgabe.
- Seit 4.14.1 enden die Plugin-Prozesse von Grafana (``gpx_*``) mit ``grafana.exe``: Die Aufgabe
  startet Grafana über ``infraportal.runlogged`` in einem Job-Objekt. Das Wegräumen vor einem
  Start (``_clear_grafana``) bleibt als zweite Sicherung und notiert, was es gesehen hat.
"""

from __future__ import annotations

import ctypes
import logging
import os
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from ctypes import wintypes
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlsplit

from ..audit import ACTOR_SYSTEM, AuditLog
from ..db import Database, utc_now
from ..jobs import JOB_BUNDLE_WATCHDOG, run_periodic
from .config import MonitoringSettings

logger = logging.getLogger(__name__)

CHECK_SECONDS = 60
"""Takt der Prüfung."""
FAILED_CHECKS = 2
"""So viele Prüfungen hintereinander ohne Antwort, bis ein Dienst als ausgefallen gilt."""
RETRY_SECONDS = 300
"""Mindestabstand zweier Startversuche desselben Dienstes."""
MAX_ATTEMPTS = 3
"""So viele Startversuche hintereinander; danach nur noch die Meldung."""
GRACE_SECONDS = 300
"""So lange nach dem Start des Portals greift der Wächter nicht ein (Hochfahren, Update)."""
PROBE_TIMEOUT = 5.0
TOOL_TIMEOUT = 30
OUTPUT_LIMIT = 200
"""So viel von der Ausgabe von schtasks.exe steht höchstens im Protokoll und auf der Seite."""
HIDDEN_LIMIT = 20
"""So viele nicht lesbare Prozesse nennt eine Protokollzeile höchstens beim Namen."""

ACTION_RESTART = "Monitoring-Dienst neu starten"
ACTION_RECOVERED = "Monitoring-Dienst läuft wieder"
OUTCOME_FAILED = "gescheitert"


@dataclass(frozen=True)
class Service:
    key: str
    title: str
    task: str
    """Name der Aufgabe, wie ``install.ps1`` sie mit dem vorgegebenen ``-TaskName`` anlegt."""


PROMETHEUS = Service("prometheus", "Prometheus", "infraportal-prometheus")
ALERTMANAGER = Service("alertmanager", "Alertmanager", "infraportal-alertmanager")
BLACKBOX = Service("blackbox", "Blackbox Exporter", "infraportal-blackbox")
GRAFANA = Service("grafana", "Grafana", "infraportal-grafana")
SERVICES = (PROMETHEUS, ALERTMANAGER, BLACKBOX, GRAFANA)
TASK_NAMES = frozenset(service.task for service in SERVICES)
"""Die einzigen Aufgaben, die der Wächter je abfragt oder startet."""


def watched(config: MonitoringSettings) -> tuple[tuple[Service, str], ...]:
    """(Dienst, Adresse) der Dienste, die zu dieser Installation gehören."""
    if not config.enabled:
        return ()
    found = [(PROMETHEUS, config.prometheus_url), (ALERTMANAGER, config.alertmanager_url)]
    if config.probes:
        found.append((BLACKBOX, config.blackbox_url))
    if config.grafana:
        found.append((GRAFANA, config.grafana_url))
    return tuple(found)


# --- Entscheidung --------------------------------------------------------------------------------


class Step(Enum):
    NONE = "none"
    START = "start"
    GIVE_UP = "give_up"
    RECOVERED = "recovered"


@dataclass(frozen=True)
class Health:
    """Was der Wächter über einen Dienst weiß; beginnt mit jeder Antwort des Dienstes neu."""

    failures: int = 0
    """Prüfungen ohne Antwort hintereinander."""
    attempts: int = 0
    """Startversuche seit der letzten Antwort."""
    last_attempt: float | None = None
    """Zeitpunkt des letzten Versuchs (monoton), auch eines übersprungenen."""
    given_up: bool = False

    def skipped(self) -> Health:
        """Der fällige Versuch fand nicht statt (keine Aufgabe): zählt nicht, bremst aber."""
        return replace(self, attempts=max(self.attempts - 1, 0))


def decide(health: Health, *, up: bool, now: float) -> tuple[Health, Step]:
    """Der nächste Schritt für einen Dienst nach einer Prüfung; ``now`` ist eine monotone Uhr."""
    if up:
        return Health(), Step.RECOVERED if health.attempts or health.given_up else Step.NONE
    current = replace(health, failures=health.failures + 1)
    if current.failures < FAILED_CHECKS or current.given_up:
        return current, Step.NONE
    if current.last_attempt is not None and now - current.last_attempt < RETRY_SECONDS:
        return current, Step.NONE
    if current.attempts >= MAX_ATTEMPTS:
        return replace(current, given_up=True), Step.GIVE_UP
    return replace(current, attempts=current.attempts + 1, last_attempt=now), Step.START


def idle_reason(*, platform: str, bundle: bool, switch: bool, uptime: float) -> str:
    """Warum der Wächter gerade nichts tut; leer, wenn er prüft."""
    if platform != "win32":
        return "nur unter Windows"
    if not bundle:
        return "Bündel nicht eingerichtet"
    if not switch:
        return "abgeschaltet"
    if uptime < GRACE_SECONDS:
        return "wartet nach dem Start des Portals"
    return ""


# --- Zustand für die Seite „Zustand“ --------------------------------------------------------------


@dataclass
class Note:
    restarted_at: datetime | None = None
    """Der Dienst antwortet wieder, nachdem der Wächter seine Aufgabe zu dieser Zeit startete."""
    started_at: datetime | None = None
    """Letzter gelungener Aufruf von schtasks.exe im laufenden Ausfall."""
    attempts: int = 0
    down: bool = False
    problem: str = ""
    """Grund des letzten gescheiterten Versuchs bzw. des Aufgebens."""
    given_up: bool = False


@dataclass
class WatchdogState:
    """Überlebt den Neuaufbau der Anwendung (``shared.keep``), nicht den Neustart des Portals."""

    since: float = field(default_factory=time.monotonic)
    health: dict[str, Health] = field(default_factory=dict)
    notes: dict[str, Note] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)


@dataclass(frozen=True)
class ServiceLine:
    title: str
    task: str
    note: Note


@dataclass(frozen=True)
class WatchdogView:
    enabled: bool
    lines: tuple[ServiceLine, ...]


def view(
    config: MonitoringSettings, state: WatchdogState, *, platform: str = sys.platform
) -> WatchdogView | None:
    """Für die Seite „Zustand“; None, wo es den Wächter nicht gibt (Docker, kein Bündel)."""
    if platform != "win32" or not config.enabled:
        return None
    with state.lock:
        lines = tuple(
            ServiceLine(service.title, service.task, replace(state.notes.get(service.key, Note())))
            for service, _url in watched(config)
        )
    return WatchdogView(enabled=config.watchdog, lines=lines)


# --- Windows: Port, Aufgabe, Prozesse -------------------------------------------------------------


def port_open(url: str, timeout: float = PROBE_TIMEOUT) -> bool:
    """Lauscht jemand auf dem Port der Adresse? Mehr fragt der Wächter nicht (siehe oben)."""
    parts = urlsplit(url)
    host = parts.hostname
    if not host:
        return False
    port = parts.port or (443 if parts.scheme == "https" else 80)
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def schtasks_command(action: str, task: str) -> list[str]:
    """Der Aufruf von schtasks.exe: voller Pfad, fester Aufgabenname, keine Shell."""
    if action not in ("/Query", "/Run"):
        raise ValueError("unbekannter Aufruf")
    if task not in TASK_NAMES:
        raise ValueError("unbekannte Aufgabe")
    root = os.environ.get("SYSTEMROOT") or r"C:\Windows"
    return [str(Path(root) / "System32" / "schtasks.exe"), action, "/TN", task]


def short_output(raw: bytes) -> str:
    """Ausgabe eines Werkzeugs in einer Zeile, gekürzt; schtasks.exe schreibt im OEM-Zeichensatz."""
    text = " ".join(raw.decode("oem" if sys.platform == "win32" else "utf-8", "replace").split())
    return text[:OUTPUT_LIMIT]


class TaskTool(Protocol):
    def exists(self, task: str) -> bool: ...

    def start(self, task: str) -> str:
        """Startet die Aufgabe; leer bei Erfolg, sonst der Grund."""
        ...


class Schtasks:
    """Die Aufgabenplanung über ``schtasks.exe`` (Bordmittel von Windows)."""

    def _run(self, action: str, task: str) -> tuple[int, str]:
        try:
            done = subprocess.run(  # noqa: S603 - fester Pfad, Name aus TASK_NAMES, keine Shell
                schtasks_command(action, task),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=TOOL_TIMEOUT,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except subprocess.TimeoutExpired:
            return -1, f"schtasks.exe antwortet nicht ({TOOL_TIMEOUT} s)"
        except OSError as exc:
            return -1, f"schtasks.exe nicht aufrufbar ({type(exc).__name__})"
        return done.returncode, short_output(done.stderr or done.stdout)

    def exists(self, task: str) -> bool:
        return self._run("/Query", task)[0] == 0

    def start(self, task: str) -> str:
        code, output = self._run("/Run", task)
        if code == 0:
            return ""
        return f"schtasks.exe meldet {code}: {output}" if output else f"schtasks.exe meldet {code}"


@dataclass(frozen=True)
class Process:
    pid: int
    path: str


@dataclass(frozen=True)
class Scan:
    """Was das Portal von den laufenden Programmen eines Ordners sieht."""

    found: tuple[Process, ...] = ()
    """Programme, deren Datei im Ordner liegt."""
    hidden: tuple[str, ...] = ()
    """Prozesse mit einem Namen von Grafana, deren Pfad das Konto des Portals nicht lesen darf
    (``Name (PID, Fehler)``). Ob sie aus dem Ordner laufen, ist damit offen; beendet wird keiner."""
    problem: str = ""
    """Warum sich die Prozessliste nicht lesen ließ; sonst leer."""


def looks_like_grafana(name: str) -> bool:
    """Heißt ein Prozess wie Grafana oder eines seiner Plugins? Nur für die Protokollzeile."""
    name = name.lower()
    return name == "grafana.exe" or name.startswith("gpx_")


def is_under(path: str, folder: Path) -> bool:
    """Liegt der Programmpfad in diesem Ordner? Ein Nachbarordner gleichen Anfangs zählt nicht."""
    prefix = str(folder).rstrip("\\/") + os.sep
    return os.path.normcase(path).startswith(os.path.normcase(prefix))


_QUERY_LIMITED = 0x1000
_TERMINATE = 0x0001


def _image_path(kernel32: Any, handle: Any) -> str:
    size = wintypes.DWORD(32768)
    buffer = ctypes.create_unicode_buffer(size.value)
    found = kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size))
    return buffer.value if found else ""


def _kernel32() -> Any:
    if sys.platform != "win32":
        raise OSError("nur unter Windows")
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.TerminateProcess.argtypes = (wintypes.HANDLE, wintypes.UINT)
    kernel32.QueryFullProcessImageNameW.argtypes = (
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    )
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
    for walk in (kernel32.Process32FirstW, kernel32.Process32NextW):
        walk.argtypes = (wintypes.HANDLE, ctypes.POINTER(_ProcessEntry))
    return kernel32


class _ProcessEntry(ctypes.Structure):
    """PROCESSENTRY32W: Prozessnummer und Name der Programmdatei, ohne den Prozess zu öffnen."""

    _fields_ = (
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    )


_SNAP_PROCESSES = 0x2
_INVALID_HANDLE = wintypes.HANDLE(-1).value


def _process_names(kernel32: Any) -> list[tuple[int, str]] | None:
    """(Prozessnummer, Dateiname) aller Prozesse; None, wenn Windows die Liste nicht gibt."""
    snapshot = kernel32.CreateToolhelp32Snapshot(_SNAP_PROCESSES, 0)
    if not snapshot or snapshot == _INVALID_HANDLE:
        return None
    names: list[tuple[int, str]] = []
    try:
        entry = _ProcessEntry()
        entry.dwSize = ctypes.sizeof(_ProcessEntry)
        more = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            names.append((int(entry.th32ProcessID), str(entry.szExeFile)))
            more = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snapshot)
    return names


def scan_folder(folder: Path) -> Scan:
    """Laufende Programme, deren Datei in ``folder`` liegt. Nur lesend.

    Den Pfad eines Prozesses gibt Windows nur, wenn das Konto des Portals ihn öffnen darf. Die
    Namen aller Prozesse gibt es ohne dieses Recht: Heißt ein nicht lesbarer Prozess wie Grafana
    oder ein Plugin, steht er in ``hidden`` (seit 4.14.1), damit das Protokoll zeigt, dass der
    Wächter ihn nicht sehen konnte."""
    if sys.platform != "win32":
        return Scan()
    kernel32 = _kernel32()
    names = _process_names(kernel32)
    if names is None:
        return Scan(problem=f"Prozessliste nicht lesbar (Fehler {ctypes.get_last_error()})")
    found: list[Process] = []
    hidden: list[str] = []
    for pid, name in names:
        if pid in (0, os.getpid()):
            continue
        handle = kernel32.OpenProcess(_QUERY_LIMITED, False, pid)
        if not handle:
            if looks_like_grafana(name):
                hidden.append(f"{name} (PID {pid}, Fehler {ctypes.get_last_error()})")
            continue
        try:
            path = _image_path(kernel32, handle)
            error = 0 if path else ctypes.get_last_error()
        finally:
            kernel32.CloseHandle(handle)
        if path and is_under(path, folder):
            found.append(Process(pid, path))
        elif not path and looks_like_grafana(name):
            hidden.append(f"{name} (PID {pid}, Pfad nicht lesbar, Fehler {error})")
    return Scan(tuple(found), tuple(hidden))


def end_process(process: Process) -> bool:
    """Beendet genau diesen Prozess. Der Pfad wird am selben Handle noch einmal gelesen: Eine
    inzwischen neu vergebene Prozessnummer trifft so kein fremdes Programm."""
    if sys.platform != "win32" or process.pid == os.getpid():
        return False
    kernel32 = _kernel32()
    handle = kernel32.OpenProcess(_QUERY_LIMITED | _TERMINATE, False, process.pid)
    if not handle:
        return False
    try:
        if os.path.normcase(_image_path(kernel32, handle)) != os.path.normcase(process.path):
            return False
        return bool(kernel32.TerminateProcess(handle, 1))
    finally:
        kernel32.CloseHandle(handle)


def bundled_grafana_home() -> Path | None:
    """Der Grafana-Ordner des Windows-Pakets (``<Programmordner>\\monitoring\\grafana``) neben dem
    Python des Pakets; None, wenn das Portal nicht aus dem Paket läuft."""
    home = Path(sys.executable).resolve().parent.parent / "monitoring" / "grafana"
    return home if (home / "bin" / "grafana.exe").is_file() else None


# --- Lauf ----------------------------------------------------------------------------------------


class Watchdog:
    def __init__(
        self,
        config: MonitoringSettings,
        state: WatchdogState,
        *,
        audit: AuditLog | None = None,
        platform: str = sys.platform,
        probe: Callable[[str], bool] = port_open,
        tasks: TaskTool | None = None,
        clock: Callable[[], float] = time.monotonic,
        grafana_home: Callable[[], Path | None] = bundled_grafana_home,
        processes: Callable[[Path], Scan] = scan_folder,
        end: Callable[[Process], bool] = end_process,
    ) -> None:
        self.config = config
        self.state = state
        self._audit = audit
        self._platform = platform
        self._probe = probe
        self._tasks: TaskTool = tasks or Schtasks()
        self._clock = clock
        self._grafana_home = grafana_home
        self._processes = processes
        self._end = end

    def run(self) -> str:
        """Eine Prüfung aller Dienste; liefert die Kurzfassung für die Seite Info."""
        now = self._clock()
        reason = idle_reason(
            platform=self._platform,
            bundle=self.config.enabled,
            switch=self.config.watchdog,
            uptime=now - self.state.since,
        )
        if reason:
            if not self.config.watchdog:
                # Abgeschaltet heißt auch: keine alten Meldungen mehr auf der Seite.
                with self.state.lock:
                    self.state.health.clear()
                    self.state.notes.clear()
            return f"keine Prüfung: {reason}"
        services = watched(self.config)
        down: list[str] = []
        for service, url in services:
            if not self._check(service, url, now):
                down.append(service.title)
        if down:
            return f"{len(services)} Dienste geprüft, ohne Antwort: {', '.join(down)}"
        return f"{len(services)} Dienste geprüft, alle antworten"

    def _check(self, service: Service, url: str, now: float) -> bool:
        up = self._probe(url)
        with self.state.lock:
            health, step = decide(self.state.health.get(service.key, Health()), up=up, now=now)
            self.state.health[service.key] = health
            note = self.state.notes.setdefault(service.key, Note())
            note.down = not up
        if step is Step.RECOVERED:
            self._recovered(service, note)
        elif step is Step.START:
            self._start(service, health, note)
        elif step is Step.GIVE_UP:
            self._give_up(service, note)
        return up

    def _recovered(self, service: Service, note: Note) -> None:
        with self.state.lock:
            started = note.started_at
            self.state.notes[service.key] = Note(restarted_at=started)
        if started is None:
            logger.info("Wächter: %s antwortet wieder", service.title)
            return
        logger.info("Wächter: %s antwortet wieder nach dem Start der Aufgabe", service.title)
        self._record(ACTION_RECOVERED, f"{service.title} (Aufgabe {service.task})", "ok")

    def _start(self, service: Service, health: Health, note: Note) -> None:
        if not self._tasks.exists(service.task):
            # Ohne Aufgabe (anderer -TaskName, Grafana abgewählt) gibt es nichts zu starten und
            # nichts zu melden; die Abfrage wiederholt sich im Abstand der Versuche.
            with self.state.lock:
                self.state.health[service.key] = health.skipped()
            logger.debug("Wächter: Aufgabe %s nicht vorhanden", service.task)
            return
        problem = self._clear_grafana() if service is GRAFANA else ""
        problem = problem or self._tasks.start(service.task)
        target = f"{service.title} (Aufgabe {service.task}), Versuch {health.attempts}"
        with self.state.lock:
            note.attempts = health.attempts
            note.problem = problem
            if not problem:
                note.started_at = utc_now()
        if problem:
            logger.warning("Wächter: %s nicht neu gestartet: %s", target, problem)
            self._record(ACTION_RESTART, f"{target}: {problem}", OUTCOME_FAILED)
        else:
            logger.warning("Wächter: %s antwortete nicht, Aufgabe gestartet", target)
            self._record(ACTION_RESTART, target, "ok")

    def _give_up(self, service: Service, note: Note) -> None:
        with self.state.lock:
            note.given_up = True
            note.problem = note.problem or (
                f"antwortet nach {MAX_ATTEMPTS} Startversuchen weiter nicht"
            )
            problem = note.problem
        logger.error(
            "Wächter: %s antwortet nach %d Startversuchen nicht; kein weiterer Versuch (%s)",
            service.title,
            MAX_ATTEMPTS,
            problem,
        )
        self._record(
            ACTION_RESTART,
            f"{service.title} (Aufgabe {service.task}): aufgegeben nach {MAX_ATTEMPTS} Versuchen",
            OUTCOME_FAILED,
        )

    def _clear_grafana(self) -> str:
        """Räumt liegen gebliebene Plugin-Prozesse (gpx_*) weg, bevor Grafana neu startet.

        Beendet wird nur, was aus dem Grafana-Ordner des Pakets läuft, nie nach Namen. Läuft
        ``grafana.exe`` selbst noch (Start mit Migration der Datenbank, oder es hängt), bleibt
        alles stehen: Das liefert den Grund, warum nicht neu gestartet wird.

        Seit 4.14.1 nur noch die zweite Sicherung (die Plugin-Prozesse enden mit ``grafana.exe``,
        siehe ``runlogged``) und mit Protokoll: Je Startversuch steht da, was der Wächter im
        Ordner sah und was er nicht lesen durfte. Es kam vor, dass er nichts
        beendete und keine Zeile schrieb; ob er den Ordner nicht fand oder die Prozesse nicht sah,
        blieb
        offen.
        Die Zeilen fallen nur bei einem Startversuch an, höchstens drei je Ausfall."""
        home = self._grafana_home()
        if home is None:
            logger.info(
                "Wächter: kein Grafana-Ordner des Pakets neben %s; "
                "liegen gebliebene Prozesse nicht geprüft",
                Path(sys.executable).parent,
            )
            return ""
        scan = self._processes(home)
        running = scan.found
        logger.info("Wächter: %d Prozesse aus dem Grafana-Ordner %s gefunden", len(running), home)
        if scan.problem:
            logger.warning("Wächter: Grafana-Ordner nicht geprüft: %s", scan.problem)
        if scan.hidden:
            logger.warning(
                "Wächter: %d Prozesse mit einem Namen von Grafana darf das Portal nicht lesen; "
                "nicht beendet: %s",
                len(scan.hidden),
                ", ".join(scan.hidden[:HIDDEN_LIMIT]),
            )
        main = os.path.normcase(str(home / "bin" / "grafana.exe"))
        if any(os.path.normcase(process.path) == main for process in running):
            return "grafana.exe läuft, lauscht aber nicht; nicht neu gestartet"
        for process in running:
            ended = self._end(process)
            logger.log(
                logging.INFO if ended else logging.WARNING,
                "Wächter: %s (PID %d) aus dem Grafana-Ordner %s",
                Path(process.path).name,
                process.pid,
                "beendet" if ended else "nicht beendet",
            )
        return ""

    def _record(self, action: str, target: str, outcome: str) -> None:
        if self._audit is not None:
            self._audit.record(ACTOR_SYSTEM, "", action, target=target, outcome=outcome)


async def run_watchdog(watchdog: Watchdog, database: Database) -> None:
    """Jede Minute prüfen; der Lauf steht auf der Seite Info."""
    await run_periodic(
        JOB_BUNDLE_WATCHDOG,
        watchdog.run,
        interval=CHECK_SECONDS,
        first_delay=CHECK_SECONDS,
        log=logger,
        database=database,
        summary=lambda text: text,
    )
