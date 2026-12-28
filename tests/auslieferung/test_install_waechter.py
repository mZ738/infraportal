"""Seit 4.13.0: install.ps1 erlaubt dem Konto des Portals, die Monitoring-Aufgaben zu starten.

Der Wächter des Portals (``monitoring/watchdog.py``) startet die Aufgabe eines ausgefallenen
Dienstes mit ``schtasks.exe /Run``. Die Aufgabenplanung gibt dem Konto einer Aufgabe an ihr nur
Leserechte; ``install.ps1`` ergänzt Lesen und Ausführen. Die Funktion, die die
Sicherheitsbeschreibung umrechnet, läuft hier unverändert unter Windows PowerShell 5.1. Eine
Aufgabe legt der Test nicht an und fasst keine an.
"""

from __future__ import annotations

import re
from pathlib import Path

from .test_texterkennung_paket import INSTALL, _powershell, _write, needs_powershell

START = "function Add-TaskStartRight("
END = "function Grant-TaskStart("
LOCAL_SERVICE = "S-1-5-19"
# So legt die Aufgabenplanung eine Aufgabe im Stammordner an, die ein Admin für „Lokaler Dienst“
# registriert: geerbte Einträge, dazu Lesen für das Konto der Aufgabe.
REGISTERED = "D:AI(A;ID;0x1f019f;;;BA)(A;ID;0x1f019f;;;SY)(A;ID;FA;;;BA)(A;;FR;;;LS)"


def _aces(sddl: str) -> list[str]:
    return re.findall(r"\([^)]*\)", sddl)


def test_every_monitoring_task_gets_the_right_before_it_starts() -> None:
    loop = INSTALL[INSTALL.index("foreach ($job in $monitoringJobs) {") :]
    loop = loop[: loop.index("# --- 5. IIS")]
    register, grant, start = (
        loop.index("Register-ScheduledTask -TaskName $job.Name"),
        loop.index("Grant-TaskStart $job.Name $serviceSid"),
        loop.index("Start-ScheduledTask -TaskName $job.Name"),
    )
    assert register < grant < start
    # Die Aufgabe des Portals selbst bekommt das Recht nicht: Das Portal startet sich nicht neu.
    assert INSTALL.count("Grant-TaskStart $") == 1


def test_a_failing_grant_does_not_end_the_installation() -> None:
    body = INSTALL[INSTALL.index(END) : INSTALL.index("function Invoke-Portal(")]
    assert "try {" in body
    assert "Write-Warning" in body[body.index("catch {") :]
    # Nur die Zugriffsliste wird gelesen und gesetzt, Besitzer und Gruppe bleiben.
    assert "GetSecurityDescriptor(4)" in body
    assert "SetSecurityDescriptor($wanted, 0)" in body


@needs_powershell
def test_the_account_gets_read_and_execute_and_nothing_else_changes(tmp_path: Path) -> None:
    section = INSTALL[INSTALL.index(START) : INSTALL.index(END)]
    script = _write(
        tmp_path / "recht.ps1",
        "param([string] $Sddl, [string] $Sid)\n"
        'Set-StrictMode -Version Latest\n$ErrorActionPreference = "Stop"\n'
        + section
        + "Write-Output (Add-TaskStartRight $Sddl $Sid)\n",
    )

    def convert(sddl: str, sid: str = LOCAL_SERVICE) -> str:
        return _powershell(script, "-Sddl", f"'{sddl}'", "-Sid", f"'{sid}'")

    granted = convert(REGISTERED)
    assert "FEHLER" not in granted
    assert granted.startswith("D:AI(")
    # 0x1200a9 = Lesen und Ausführen: Damit darf das Konto die Aufgabe starten.
    assert _aces(granted) == [*_aces(REGISTERED), "(A;;0x1200a9;;;LS)"]
    # Ein zweiter Lauf des Installers ändert nichts mehr.
    assert convert(granted) == granted
    # Vollzugriff enthält das Recht schon.
    full = "D:(A;;FA;;;SY)(A;;FA;;;LS)"
    assert convert(full) == full
    # Ein gMSA steht mit seiner SID da; das Recht eines anderen Kontos zählt nicht.
    gmsa = "S-1-5-21-1111111111-2222222222-3333333333-1105"
    other = convert("D:(A;;FA;;;BA)(A;;0x1200a9;;;LS)", gmsa)
    assert _aces(other) == ["(A;;FA;;;BA)", "(A;;0x1200a9;;;LS)", f"(A;;0x1200a9;;;{gmsa})"]
    # Ein Verbot für das Konto ist kein Recht.
    denied = convert("D:(D;;0x1200a9;;;LS)(A;;FA;;;BA)")
    assert _aces(denied)[-1] == "(A;;0x1200a9;;;LS)"
    # Ohne Zugriffsliste rechnet die Funktion nichts um.
    assert convert("O:BAG:SY").startswith("FEHLER")
