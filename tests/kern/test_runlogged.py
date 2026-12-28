"""Starter mit Protokolldatei für die Windows-Aufgaben des Monitoring-Bündels (seit 3.50.0)."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

import infraportal
from infraportal import runlogged

SRC = str(Path(infraportal.__file__).resolve().parent.parent)


def test_rotate_moves_only_a_file_over_the_limit(tmp_path: Path) -> None:
    log = tmp_path / "a.log"
    assert runlogged.rotate(log) is False  # fehlt
    log.write_bytes(b"x" * 10)
    assert runlogged.rotate(log, limit=10) is False
    log.write_bytes(b"x" * 11)
    (tmp_path / "a.log.1").write_bytes(b"alt")
    assert runlogged.rotate(log, limit=10) is True
    assert not log.exists()
    assert (tmp_path / "a.log.1").read_bytes() == b"x" * 11


def test_output_of_both_streams_is_appended_and_the_exit_code_kept(tmp_path: Path) -> None:
    log = tmp_path / "neu" / "p.log"
    code = "import sys; print('aus'); print('fehler', file=sys.stderr); sys.exit(3)"
    command = ["--log", str(log), "--", sys.executable, "-c", code, "--flag=wert"]
    assert runlogged.main(command) == 3
    assert runlogged.main(command) == 3
    text = log.read_text(encoding="utf-8")
    assert text.count("aus") == 2
    assert text.count("fehler") == 2


def test_the_program_is_required(tmp_path: Path) -> None:
    # Die Datei ist seit 4.14.1 freigestellt (Grafana), das Programm nicht.
    with pytest.raises(SystemExit):
        runlogged.main(["--log", str(tmp_path / "p.log")])
    with pytest.raises(SystemExit):
        runlogged.main([])


def _alive(pid: int) -> bool:
    """Windows: Läuft der Prozess noch? (Griff öffnen und ohne Warten abfragen.)"""
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32")  # type: ignore[attr-defined]
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.WaitForSingleObject.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
    kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
    handle = kernel32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    if not handle:
        return False
    try:
        return kernel32.WaitForSingleObject(handle, 0) == 258  # WAIT_TIMEOUT
    finally:
        kernel32.CloseHandle(handle)


@pytest.mark.skipif(sys.platform != "win32", reason="Job-Objekt gibt es nur unter Windows")
def test_the_program_ends_with_the_starter(tmp_path: Path) -> None:
    """Die Aufgabenplanung beendet nur den Starter; das Programm darf nicht weiterlaufen."""
    log = tmp_path / "p.log"
    code = "import os, time; print(os.getpid(), flush=True); time.sleep(120)"
    program = [sys.executable, "-c", code]
    starter = subprocess.Popen(  # noqa: S603
        [sys.executable, "-m", "infraportal.runlogged", "--log", str(log), "--", *program],
        env={**os.environ, "PYTHONPATH": SRC},
    )
    try:
        child = 0
        for _ in range(100):
            if log.exists() and log.read_text().strip().isdigit():
                child = int(log.read_text().strip())
                break
            time.sleep(0.1)
        assert child, "das Programm hat nicht geschrieben"
        assert _alive(child)
        starter.kill()
        starter.wait(timeout=10)
        for _ in range(50):
            if not _alive(child):
                break
            time.sleep(0.1)
        assert not _alive(child)
    finally:
        if starter.poll() is None:
            starter.kill()
        starter.wait(timeout=10)


def test_without_a_log_the_output_is_dropped_and_no_file_appears(tmp_path: Path) -> None:
    """Seit 4.14.1, für Grafana: Es schreibt sein Protokoll selbst."""
    code = "import sys; print('aus'); print('fehler', file=sys.stderr); sys.exit(4)"
    assert runlogged.main(["--", sys.executable, "-c", code, "--flag=wert"]) == 4
    assert list(tmp_path.iterdir()) == []


GRANDCHILD = (
    "import os, subprocess, sys, time\n"
    "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
    "open(sys.argv[1] + '.tmp', 'w').write(f'{os.getpid()} {child.pid}')\n"
    "os.replace(sys.argv[1] + '.tmp', sys.argv[1])\n"
    "time.sleep(120)\n"
)
"""Ein Programm, das wie grafana.exe selbst ein weiteres startet (dort: ein Plugin ``gpx_*``)."""


def _end(pid: int) -> None:
    """Windows: beendet den Prozess hart, wie ein Absturz oder der Task-Manager."""
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32")  # type: ignore[attr-defined]
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.TerminateProcess.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
    kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
    handle = kernel32.OpenProcess(0x0001, False, pid)  # PROCESS_TERMINATE
    assert handle
    try:
        assert kernel32.TerminateProcess(handle, 1)
    finally:
        kernel32.CloseHandle(handle)


def _gone(pid: int) -> bool:
    for _ in range(100):
        if not _alive(pid):
            return True
        time.sleep(0.1)
    return False


@pytest.mark.skipif(sys.platform != "win32", reason="Job-Objekt gibt es nur unter Windows")
@pytest.mark.parametrize("ended", ["programm", "starter"])
def test_what_the_program_started_ends_with_it(tmp_path: Path, ended: str) -> None:
    """Seit 4.14.1 startet auch Grafana über den Starter. Endet ``grafana.exe`` (beendet,
    abgestürzt) oder hält die Aufgabenplanung die Aufgabe an, dürfen seine Plugin-Prozesse nicht
    liegen bleiben: Bis 4.14.0 sammelten sie sich an und hielten Dateien des Pakets offen."""
    pids = tmp_path / "pids.txt"
    starter = subprocess.Popen(  # noqa: S603
        [
            sys.executable,
            "-m",
            "infraportal.runlogged",
            "--",
            sys.executable,
            "-c",
            GRANDCHILD,
            str(pids),
        ],
        env={**os.environ, "PYTHONPATH": SRC},
    )
    program = grandchild = 0
    try:
        for _ in range(150):
            if pids.exists():
                program, grandchild = (int(part) for part in pids.read_text().split())
                break
            time.sleep(0.1)
        assert program, "das Programm hat nicht geschrieben"
        assert _alive(program)
        assert _alive(grandchild)
        if ended == "programm":
            _end(program)
            # Der Starter endet mit dem Programm: Für den Wächter des Portals gibt es damit kein
            # „Starter läuft, Programm nicht“, und die Aufgabe gilt als beendet.
            assert starter.wait(timeout=20) == 1
        else:
            starter.kill()
            starter.wait(timeout=10)
            assert _gone(program)
        assert _gone(grandchild)
    finally:
        if starter.poll() is None:
            starter.kill()
        starter.wait(timeout=10)
        for pid in (program, grandchild):
            if pid and _alive(pid):
                _end(pid)
