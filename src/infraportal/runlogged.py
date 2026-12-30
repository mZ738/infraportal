"""Startet ein Programm und schreibt seine Ausgabe in eine Datei (seit 3.50.0).

Für die Windows-Aufgaben des Monitoring-Bündels: Prometheus, Alertmanager und Blackbox Exporter
schreiben nur auf die Konsole, und eine Aufgabe der Aufgabenplanung verwirft das. Aufruf::

    python runlogged.py [--log <Datei>] -- <Programm> [Argumente …]

Der Paketbau legt diese Datei mit einer eigenen Kopie des Python nach ``monitoring\\starter``: So
kann ein Update das Python des Portals ersetzen, während die Programme weiterlaufen. Deshalb hier
nur die Standardbibliothek. Jede Änderung an dieser Datei startet beim nächsten Update alle vier
Programme einmal neu.

- Die Ausgabe (stdout und stderr) wird an die Datei angehängt.
- Ist die Datei beim Start größer als 10 MB, wandert sie vorher nach ``<Datei>.1``.
- Ohne ``--log`` (seit 4.14.1, für Grafana) wird die Ausgabe verworfen und keine Datei angelegt:
  Grafana schreibt sein Protokoll selbst und dieselben Zeilen auf die Konsole; mit Datei stünde
  jede Zeile doppelt da.
- Unter Windows endet das Programm mit diesem Starter: Hält die Aufgabenplanung die Aufgabe an,
  beendet sie nur den Starter. Ein Job-Objekt (KILL_ON_JOB_CLOSE) nimmt das Programm mit; sonst
  liefe es weiter und hielte Port und Programmdatei fest.
- Im Job-Objekt liegt auch, was das Programm selbst startet (Grafana: ein Prozess ``gpx_*`` je
  Plugin). Endet das Programm, endet der Starter mit dessen Rückgabewert, das Job-Objekt
  schließt sich, und diese Prozesse enden mit. Bis 4.14.0 startete Grafana ohne Starter, und
  seine Plugin-Prozesse blieben nach jedem Ende von ``grafana.exe`` liegen.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

ROTATE_BYTES = 10 * 1024 * 1024
"""Ab dieser Größe wird beim Start rotiert; es bleibt eine Vorgängerdatei."""

_JOB: object = None
"""Das Job-Objekt bleibt offen, solange der Starter läuft."""


def rotate(log: Path, limit: int = ROTATE_BYTES) -> bool:
    """Schiebt eine zu große Datei nach ``<Datei>.1``; True, wenn rotiert wurde."""
    try:
        if log.stat().st_size <= limit:
            return False
        os.replace(log, log.with_name(log.name + ".1"))
    except OSError:
        return False
    return True


def tie_children_to_this_process() -> bool:
    """Windows: Kindprozesse enden mit diesem Prozess. Sonst und bei Fehlern False."""
    global _JOB
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    class BasicLimits(ctypes.Structure):
        _fields_ = (
            ("PerProcessUserTimeLimit", ctypes.c_longlong),
            ("PerJobUserTimeLimit", ctypes.c_longlong),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        )

    class ExtendedLimits(ctypes.Structure):
        _fields_ = (
            ("BasicLimitInformation", BasicLimits),
            ("IoInfo", ctypes.c_ulonglong * 6),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        )

    kill_on_job_close = 0x2000
    extended_limit_information = 9
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
    kernel32.SetInformationJobObject.argtypes = (
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    )
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        return False
    limits = ExtendedLimits()
    limits.BasicLimitInformation.LimitFlags = kill_on_job_close
    if not kernel32.SetInformationJobObject(
        job, extended_limit_information, ctypes.byref(limits), ctypes.sizeof(limits)
    ):
        return False
    if not kernel32.AssignProcessToJobObject(job, kernel32.GetCurrentProcess()):
        return False
    _JOB = job
    return True


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python runlogged.py",
        description="Startet ein Programm und hängt seine Ausgabe an eine Datei an.",
    )
    parser.add_argument("--log", type=Path, help="Protokolldatei; ohne sie wird nichts notiert")
    parser.add_argument("command", nargs="+", help="Programm und Argumente, nach --")
    args = parser.parse_args(argv)
    log: Path | None = args.log
    if log is None:
        tie_children_to_this_process()
        return subprocess.call(  # noqa: S603 - Aufruf aus install.ps1, keine Eingabe von außen
            list(args.command),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    log.parent.mkdir(parents=True, exist_ok=True)
    rotate(log)
    tie_children_to_this_process()
    with log.open("ab") as out:
        return subprocess.call(  # noqa: S603 - Aufruf aus install.ps1, keine Eingabe von außen
            list(args.command), stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT
        )


if __name__ == "__main__":
    raise SystemExit(main())
