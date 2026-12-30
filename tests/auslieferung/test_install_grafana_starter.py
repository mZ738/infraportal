"""Seit 4.14.1: Die Aufgabe von Grafana startet ``grafana.exe`` über den Starter des Pakets.

Anlass (4.13.0): ``grafana.exe`` wurde beendet, der Wächter des
Portals startete die Aufgabe nach 88 s neu. Aus dem Grafana-Ordner liefen vorher 16 Prozesse,
nachher 31: Die Plugin-Prozesse (``gpx_*``) überleben das Ende von ``grafana.exe``, wenn die
Aufgabe es direkt startet. Über ``infraportal.runlogged`` liegen sie in dessen Job-Objekt und
enden mit (``tests/kern/test_runlogged.py`` prüft das an echten Prozessen).

Die Schleife, die die Aufgaben anlegt, läuft hier unverändert unter Windows PowerShell 5.1. Die
Befehle, die eine Aufgabe anlegen, ihr Rechte geben oder sie starten, sind dabei durch Funktionen
ersetzt, die nur ausgeben: Der Test legt keine Aufgabe an und fasst keine an. Dasselbe gilt für
``uninstall.ps1``, dessen Abschnitt gegen ein echtes Programm aus einem Programmordner läuft.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import infraportal

from .test_texterkennung_paket import DEPLOY, INSTALL, _powershell, _write, needs_powershell

UNINSTALL = (DEPLOY / "windows-iis" / "uninstall.ps1").read_text(encoding="utf-8-sig")
SRC = str(Path(infraportal.__file__).resolve().parent.parent)
START = "$starterDir = Join-Path $monitoringDir"
END = "# --- 5. IIS"
HEAD = (
    "param([string] $monitoringDir, [string] $logDir, [string] $Program,"
    " [string] $ProgramArguments)\n"
    'Set-StrictMode -Version Latest\n$ErrorActionPreference = "Stop"\n'
    # Funktionen gehen in PowerShell den Befehlen gleichen Namens vor: Keine Aufgabe entsteht.
    # Write-Host, weil install.ps1 die Ausgabe von Register-ScheduledTask verwirft (Out-Null).
    "function Register-ScheduledTask($TaskName, $Action, $Trigger, $Principal, $Settings,"
    " $Description, [switch] $Force) {\n"
    '    Write-Host "AUFGABE|$TaskName|$($Action.Execute)|$($Action.Arguments)|'
    '$($Action.WorkingDirectory)"\n}\n'
    'function Grant-TaskStart($Name, $Sid) { Write-Output "RECHT|$Name|$Sid" }\n'
    'function Start-ScheduledTask($TaskName) { Write-Output "START|$TaskName" }\n'
    '$trigger = $null\n$principal = $null\n$settings = $null\n$serviceSid = "S-1-5-19"\n'
    "$keptPrograms = @()\n"
    '$programsBefore = @{ prometheus = @{ version = "1.0"; stand = "a" } }\n'
    '$programsAfter = @{ prometheus = @{ version = "1.1"; stand = "b" };'
    ' grafana = @{ version = "2.0"; stand = "c" } }\n'
    "$monitoringJobs = @(\n"
    '    @{ Name = "beispiel-prometheus"; Program = "prometheus";'
    ' Exe = $Program; Arguments = "--eins"; Log = "prometheus";'
    ' Description = "a" },\n'
    '    @{ Name = "beispiel-grafana"; Program = "grafana";'
    " Exe = $Program; Arguments = $ProgramArguments;"
    ' Description = "b" }\n'
    ")\n"
)
UNINSTALL_START = "    $installPrefix = "
UNINSTALL_END = "    Remove-Item -Path $InstallDirectory -Recurse -Force"


def _loop() -> str:
    return INSTALL[INSTALL.index(START) : INSTALL.index(END)]


def test_every_monitoring_program_starts_through_the_starter() -> None:
    loop = _loop()
    # Eine einzige Aktion für alle vier; grafana.exe steht nirgends mehr als Programm der Aufgabe.
    assert loop.count("New-ScheduledTaskAction") == 1
    assert "New-ScheduledTaskAction -Execute $starterExe" in loop
    assert "runlogged.py')`\" $jobLogArgument-- " in loop
    # Nicht über das Python des Portals: Es ließe sich sonst nicht ersetzen, während sie laufen.
    assert "$pythonExe" not in loop
    assert "-Execute $job.Exe" not in INSTALL
    # Der Eintrag von Grafana bleibt ohne Protokolldatei: Es schreibt sein Protokoll selbst.
    entry = INSTALL[INSTALL.index("Name        = $grafanaTask") :]
    assert "Log " not in entry[: entry.index("}")]


def test_an_update_registers_the_task_again() -> None:
    """Bestehende Installationen bekommen die neue Aktion beim Update: Die Aufgabe eines ersetzten
    Programms wird neu angelegt (``-Force``), und ``install.ps1`` hält sie vorher an."""
    register = re.search(r"Register-ScheduledTask -TaskName \$job\.Name[^\n]*`\r?\n[^\n]*", _loop())
    assert register is not None
    assert "-Force" in register.group(0)
    stop = INSTALL.index("foreach ($program in $replacedPrograms) {")
    assert "Stop-ScheduledTask -TaskName $programTasks[$program]" in INSTALL[stop : stop + 300]
    assert stop < INSTALL.index(START)


def test_what_older_versions_left_behind_is_still_cleared_away() -> None:
    """Die Prozesse, die eine Version bis 4.14.0 liegen ließ, räumt weiter der Installer weg."""
    wait = INSTALL[INSTALL.index("$installPrefix = $InstallDirectory.TrimEnd(") :]
    wait = wait[: wait.index('Write-Host "Kopiere Programmdateien nach $InstallDirectory"')]
    assert "Stop-Process -Id $process.Id -Force" in wait


@needs_powershell
def test_the_task_of_grafana_runs_the_starter_without_a_log(tmp_path: Path) -> None:
    script = _write(tmp_path / "schleife.ps1", HEAD + _loop())
    logs = tmp_path / "logs"
    folder = tmp_path / "mit leer"
    folder.mkdir()
    # An Stelle von grafana.exe: schreibt auf, was bei ihm ankommt.
    program = folder / "zeigen.py"
    program.write_text(
        "import json, sys\n"
        "print('auf die Konsole')\n"
        "open(sys.argv[1], 'w', encoding='utf-8').write(json.dumps(sys.argv[2:]))\n",
        encoding="utf-8",
    )
    seen = folder / "argumente.json"
    data = tmp_path / "daten ordner" / "grafana"
    # Dieselbe Form wie in install.ps1: Pfade in Anführungszeichen, auch mitten im Argument.
    arguments = f'"{program}" "{seen}" server --homepath "{folder}" "cfg:default.paths.data={data}"'
    out = _powershell(
        script,
        "-monitoringDir",
        f"'{tmp_path / 'monitoring'}'",
        "-logDir",
        f"'{logs}'",
        "-Program",
        f"'{sys.executable}'",
        "-ProgramArguments",
        f"'{arguments}'",
    )
    assert "FEHLER" not in out
    assert "prometheus: aktualisiert von 1.0 auf 1.1" in out
    assert "grafana 2.0: gestartet" in out
    starter = tmp_path / "monitoring" / "starter"
    lines = [line.split("|") for line in out.splitlines()]
    tasks = {line[1]: line for line in lines if line[0] == "AUFGABE"}
    assert list(tasks) == ["beispiel-prometheus", "beispiel-grafana"]
    # Recht und Start folgen je Aufgabe auf das Anlegen.
    assert [line[0] for line in lines if line[0] in ("AUFGABE", "RECHT", "START")] == [
        "AUFGABE",
        "RECHT",
        "START",
    ] * 2
    _kind, _name, execute, with_log, _cwd = tasks["beispiel-prometheus"]
    assert with_log == (
        f'"{starter / "runlogged.py"}" --log "{logs / "prometheus.log"}"'
        f' -- "{sys.executable}" --eins'
    )
    _kind, _name, execute, without_log, cwd = tasks["beispiel-grafana"]
    assert execute == str(starter / "python.exe")
    assert cwd == str(Path(sys.executable).parent)
    assert without_log.startswith(f'"{starter / "runlogged.py"}" -- "{sys.executable}" ')
    assert "--log" not in without_log
    # Die Aktion läuft, wie die Aufgabenplanung sie starten würde: Programm und Argumente kommen
    # an, und es entsteht keine Protokolldatei. Statt des Python im Starter-Ordner das des Tests.
    starter.mkdir(parents=True)
    shutil.copy2(Path(SRC) / "infraportal" / "runlogged.py", starter)
    done = subprocess.run(  # noqa: S603 - eigenes Skript, Python des Tests
        f'"{sys.executable}" -I {without_log}',
        capture_output=True,
        timeout=60,
        check=False,
    )
    assert (done.returncode, done.stdout, done.stderr) == (0, b"", b"")
    assert json.loads(seen.read_text(encoding="utf-8")) == [
        "server",
        "--homepath",
        str(folder),
        f"cfg:default.paths.data={data}",
    ]
    assert not logs.exists()


@needs_powershell
def test_an_unchanged_program_keeps_its_running_task(tmp_path: Path) -> None:
    """Unverändert und mit demselben Aufruf: nicht angehalten, nicht registriert, nicht gestartet.
    Ist der Aufruf anders (hier der von Grafana), wird es angehalten und neu gestartet."""
    head = HEAD.replace("$keptPrograms = @()", '$keptPrograms = @("prometheus", "grafana")')
    fakes = (
        "function Test-TaskCurrent($Name, $Execute, $Arguments, $WorkingDirectory, $Sid)"
        ' { $Name -eq "beispiel-prometheus" }\n'
        "function Get-ScheduledTask($TaskName, $ErrorAction) { $true }\n"
        'function Stop-ProgramTask($Name, $Directory) { Write-Output "STOP|$Name" }\n'
    )
    script = _write(tmp_path / "schleife.ps1", head + fakes + _loop())
    out = _powershell(
        script,
        "-monitoringDir",
        f"'{tmp_path / 'monitoring'}'",
        "-logDir",
        f"'{tmp_path}'",
        "-Program",
        f"'{sys.executable}'",
    ).splitlines()
    # Umlaute kommen über die Konsole je nach Zeichensatz anders an.
    assert re.fullmatch(r"prometheus 1\.1: unver.+ndert, l.+uft weiter", out[0])
    assert [line.split("|")[0] for line in out[1:]] == [
        "STOP",
        "AUFGABE",
        "RECHT",
        "START",
        "grafana 2.0: gestartet",
    ]


# --- uninstall.ps1 --------------------------------------------------------------------------------


def test_uninstall_removes_everything_of_grafana() -> None:
    assert '"$TaskName-blackbox", "$TaskName-grafana") {' in UNINSTALL
    # Website, Firewall-Regel und Ordner von -GrafanaPort <Port>, wie install.ps1 sie anlegt.
    assert '$grafanaSite = "$SiteName-grafana"' in INSTALL
    assert '$grafanaRule = "$SiteName Grafana (HTTPS)"' in INSTALL
    assert '$grafanaDirectory = "$SiteDirectory-grafana"' in INSTALL
    assert 'Remove-Website -Name "$SiteName-grafana"' in UNINSTALL
    assert 'Get-NetFirewallRule -DisplayName "$SiteName Grafana (HTTPS)"' in UNINSTALL
    assert 'Remove-Item -Path "$SiteDirectory-grafana" -Recurse -Force' in UNINSTALL


def test_uninstall_waits_for_the_programs_before_it_deletes() -> None:
    stop, wait, delete = (
        UNINSTALL.index("Stop-ScheduledTask -TaskName $name"),
        UNINSTALL.index(UNINSTALL_START),
        UNINSTALL.index(UNINSTALL_END),
    )
    assert stop < wait < delete
    # Bleibt ein Programm, wird nichts gelöscht, auch die Daten nicht.
    assert "throw " in UNINSTALL[wait:delete]
    assert delete < UNINSTALL.index("if ($RemoveData) {")


@needs_powershell
def test_uninstall_ends_a_program_left_running_in_the_program_folder(tmp_path: Path) -> None:
    section = UNINSTALL[UNINSTALL.index(UNINSTALL_START) : UNINSTALL.index(UNINSTALL_END)]
    head = (
        "param([string] $InstallDirectory)\n"
        'Set-StrictMode -Version Latest\n$ErrorActionPreference = "Stop"\n'
        '$installRoot = [System.IO.Path]::GetFullPath($InstallDirectory).TrimEnd("\\")\n'
    )
    script = _write(tmp_path / "abschnitt.ps1", head + section + 'Write-Output "WEITER"\n')
    program = tmp_path / "Programme" / "portal"
    plugins = program / "monitoring" / "grafana" / "data" / "plugins"
    plugins.mkdir(parents=True)
    system32 = Path(os.environ.get("WINDIR", "C:/Windows")) / "System32"
    left = plugins / "gpx_beispiel.exe"
    shutil.copy2(system32 / "ping.exe", left)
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
        assert re.search(rf"Beende gpx_beispiel \(PID {running[0].pid}\) aus ", out)
        assert "nachbar" not in out
        assert out.endswith("WEITER")
        assert running[0].wait(timeout=10) is not None
        assert running[1].poll() is None
        assert _powershell(script, "-InstallDirectory", f"'{program}'") == "WEITER"
    finally:
        for process in running:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=10)
