"""Seit 4.13.0: install.ps1 bleibt beim Kopieren der Programmdateien nicht mehr stehen.

Anlass: Ein Update von 4.8.0 auf 4.12.1 stand hinter „portal.env gesichert“. Danach
kopiert das Skript mit robocopy, ohne Ausgabe und mit dessen Vorgabe von einer Million Versuchen
im Abstand von 30 s je gesperrter Datei. Auf dem Server lief robocopy, und aus dem Programmordner
liefen noch 13 Plugin-Prozesse von Grafana (gpx_*): Stop-ScheduledTask beendet grafana.exe,
dessen Kindprozesse nicht.

Der Abschnitt, der auf das Ende der alten Prozesse wartet, läuft hier unverändert unter Windows
PowerShell 5.1 gegen ein echtes Programm aus einem Programmordner.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

from .test_texterkennung_paket import INSTALL, _powershell, _write, needs_powershell

START = "$monitoringDir = Join-Path $InstallDirectory"
END = 'Write-Host "Kopiere Programmdateien nach $InstallDirectory"'
FUNCTIONS = "function Read-ProgramStand"
HEAD = (
    "param([string] $InstallDirectory)\n"
    'Set-StrictMode -Version Latest\n$ErrorActionPreference = "Stop"\n'
    # Die Aufgabe gibt es im Test nicht.
    '$existingTask = $null\n$TaskName = "nicht-vorhanden"\n'
    '$packageRoot = "$InstallDirectory-paket"\n'
    + INSTALL[INSTALL.index(FUNCTIONS) : INSTALL.index("function Write-ProgramStand")]
)


def test_every_robocopy_call_limits_its_retries() -> None:
    calls = [line for line in INSTALL.splitlines() if "& robocopy.exe" in line]
    assert len(calls) == 2
    for call in calls:
        assert " /R:3 /W:5 " in call
    # Die Ausgabe des Kopierens der Programmdateien wird nicht mehr verworfen: Bei einem Fehler
    # nennt das Skript die Zeilen von robocopy mit der Datei.
    block = INSTALL[INSTALL.index(END) : INSTALL.index("$ocrSource = Join-Path $packageRoot")]
    assert "$copyOutput = & robocopy.exe" in block
    assert "Select-Object -Last 6" in block
    assert "install.ps1 erneut ausführen" in block


def test_the_wait_comes_after_the_backup_and_before_the_copy() -> None:
    assert INSTALL.index("portal.env gesichert") < INSTALL.index(START) < INSTALL.index(END)
    assert INSTALL.index(END) < INSTALL.index("& robocopy.exe")


def test_restarting_grafana_ends_its_plugin_processes() -> None:
    block = INSTALL[INSTALL.index("# --- 5d. Grafana mit aktueller Konfiguration") :]
    block = block[: block.index("# --- 6. ")]
    stop, kill, start = (
        block.index("Stop-ScheduledTask -TaskName $grafanaTask"),
        block.rindex("$_.Path.StartsWith($grafanaHome"),
        block.index("Start-ScheduledTask -TaskName $grafanaTask"),
    )
    assert stop < kill < start
    assert "Stop-Process -Force" in block[kill:start]


@needs_powershell
def test_a_program_left_running_in_the_program_folder_is_ended(tmp_path: Path) -> None:
    section = INSTALL[INSTALL.index(START) : INSTALL.index(END)]
    script = _write(tmp_path / "abschnitt.ps1", HEAD + section + 'Write-Output "WEITER"\n')
    program = tmp_path / "Programme" / "portal"
    (program / "python").mkdir(parents=True)
    system32 = Path(os.environ.get("WINDIR", "C:/Windows")) / "System32"
    left = program / "python" / "liegengeblieben.exe"
    shutil.copy2(system32 / "ping.exe", left)
    # Ein Nachbarordner mit gleichem Anfang im Namen gehört nicht dazu.
    other = tmp_path / "Programme" / "portal-alt"
    other.mkdir()
    neighbour = other / "nachbar.exe"
    shutil.copy2(system32 / "ping.exe", neighbour)
    running = [
        subprocess.Popen(  # noqa: S603 - eigene Kopie von ping.exe, feste Argumente
            [str(exe), "-n", "120", "127.0.0.1"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        for exe in (left, neighbour)
    ]
    try:
        out = _powershell(script, "-InstallDirectory", f"'{program}'")
        assert "FEHLER" not in out
        assert re.search(rf"Beende liegengeblieben \(PID {running[0].pid}\) aus ", out)
        assert "nachbar" not in out
        assert out.endswith("WEITER")
        assert running[0].wait(timeout=10) is not None
        assert running[1].poll() is None
        # Ohne laufendes Programm wartet der Abschnitt nicht und meldet nichts.
        assert _powershell(script, "-InstallDirectory", f"'{program}'") == "WEITER"
    finally:
        for process in running:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=10)
