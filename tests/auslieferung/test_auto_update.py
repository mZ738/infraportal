"""Automatisches Update unter Windows: auto-update.ps1 und was install.ps1 dafür einrichtet.

Die Funktionen des Skripts laufen hier unverändert unter Windows PowerShell 5.1. Den ganzen
Ablauf als SYSTEM (Update, gescheitertes Update mit Zurückspielen) prüft der Job „Windows-Paket &
IIS-Test“ in ci.yml mit einem echten Paket.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import pytest

from .test_texterkennung_paket import BUILD, DEPLOY, INSTALL, _powershell, _write, needs_powershell

SCRIPT = (DEPLOY / "windows-iis" / "auto-update.ps1").read_text(encoding="utf-8-sig")
UNINSTALL = (DEPLOY / "windows-iis" / "uninstall.ps1").read_text(encoding="utf-8-sig")
NAME = "infraportal-windows-x64-{}.zip"
SHA = "a" * 64


def _functions(tmp_path: Path, body: str) -> str:
    """Das Skript ohne Adminrechte und ohne den Lauf am Ende, danach ``body``."""
    text = SCRIPT.replace("#Requires -RunAsAdministrator", "").replace("\r\n", "\n")
    assert text.endswith("\nInvoke-Main\n")
    text = text.removesuffix("Invoke-Main\n")
    root = tmp_path / "auto-update"
    for name in ("intern", "status", "plan"):
        (root / name).mkdir(parents=True, exist_ok=True)
    script = _write(tmp_path / "pruefung.ps1", text + body)
    return _powershell(script, "-Root", f"'{root}'")


# Das Konto des Tests gilt als vertrauenswürdig: Die Dateien gehören ihm.
ME = (
    "$me = @([System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value)\n"
    '$state = @{ hashMark = ""; hash = ""; failed = @(); handled = ""; last = $null }\n'
)


def _package(folder: Path, version: str, content: bytes = b"Paket", digest: str = "") -> str:
    folder.mkdir(exist_ok=True)
    (folder / NAME.format(version)).write_bytes(content)
    digest = digest or hashlib.sha256(content).hexdigest()
    (folder / f"{NAME.format(version)}.sha256").write_text(f"{digest}  {NAME.format(version)}\n")
    return digest


def _find(tmp_path: Path, folder: Path, extra: str = "") -> dict[str, str] | None:
    out = _functions(
        tmp_path,
        f"{ME}{extra}\n"
        f"$found = Find-Package '{folder}' '6.0.0' $me $state\n"
        "if ($found) { $found.problem = ''; ConvertTo-Json $found -Compress } else { 'null' }\n",
    )
    return json.loads(out)


@needs_powershell
def test_the_newest_package_with_a_matching_checksum_is_ready(tmp_path: Path) -> None:
    folder = tmp_path / "pakete"
    _package(folder, "6.9.0", b"alt")
    digest = _package(folder, "6.10.0", b"neu")
    (folder / "infraportal-windows-x64-7.0.0-beta.zip").write_bytes(b"fremd")
    assert _find(tmp_path, folder) == {
        "version": "6.10.0",
        "file": NAME.format("6.10.0"),
        "sha256": digest,
        "state": "bereit",
        "problem": "",
    }


@needs_powershell
def test_packages_that_must_not_be_installed_are_named(tmp_path: Path) -> None:
    folder = tmp_path / "pakete"
    folder.mkdir()
    assert _find(tmp_path, folder) is None

    def state(extra: str = "") -> str:
        found = _find(tmp_path, folder, extra)
        assert found is not None
        return found["state"]

    _package(folder, "6.0.0")
    assert state() == "aelter"
    (folder / NAME.format("6.1.0")).write_bytes(b"ohne Summe")
    assert state() == "unvollstaendig"
    _package(folder, "6.1.0", b"halb kopiert", SHA)
    assert state() == "pruefsumme"
    (folder / f"{NAME.format('6.1.0')}.sha256").write_text("keine Summe")
    assert state() == "pruefsumme"
    digest = _package(folder, "6.1.0", b"ganz")
    assert state() == "bereit"
    assert state(f"$state.failed = @('{digest}')") == "fehlgeschlagen"


@needs_powershell
def test_a_changed_file_is_hashed_again(tmp_path: Path) -> None:
    folder = tmp_path / "pakete"
    _package(folder, "6.1.0", b"erst")
    out = _functions(
        tmp_path,
        f"{ME}$first = Find-Package '{folder}' '6.0.0' $me $state\n"
        f"[System.IO.File]::WriteAllText('{folder / NAME.format('6.1.0')}', 'untergeschoben')\n"
        f"$second = Find-Package '{folder}' '6.0.0' $me $state\n"
        '"$($first.state) $($second.state)"\n',
    )
    assert out == "bereit pruefsumme"


@needs_powershell
def test_a_folder_others_may_write_to_is_refused(tmp_path: Path) -> None:
    folder = tmp_path / "pakete"
    _package(folder, "6.1.0")
    everyone = "*S-1-1-0"
    out = _functions(
        tmp_path,
        f"{ME}"
        f"\"eigen=$([bool](Get-AccessProblem '{folder}' $me))\"\n"
        f"icacls.exe '{folder}' /grant '{everyone}:(RX)' | Out-Null\n"
        f"\"lesen=$([bool](Get-AccessProblem '{folder}' $me))\"\n"
        f"icacls.exe '{folder}' /grant '{everyone}:(AD)' | Out-Null\n"
        f"\"anlegen=$([bool](Get-AccessProblem '{folder}' $me))\"\n"
        f"\"oben=$([bool](Get-AccessProblem '{folder}' $me -ParentOnly))\"\n"
        f"icacls.exe '{folder}' /grant '{everyone}:(DC)' | Out-Null\n"
        f"\"oben-loeschen=$([bool](Get-AccessProblem '{folder}' $me -ParentOnly))\"\n"
        f"\"datei=$([bool](Get-AccessProblem '{folder / NAME.format('6.1.0')}' $me))\"\n"
        f"icacls.exe '{folder / NAME.format('6.1.0')}' /grant '{everyone}:(W)' | Out-Null\n"
        f"\"datei-schreiben=$([bool](Get-AccessProblem '{folder / NAME.format('6.1.0')}' $me))\"\n"
        f"\"paket=$((Find-Package '{folder}' '6.0.0' $me $state).state)\"\n",
    )
    assert out.split() == [
        "eigen=False",
        "lesen=False",
        "anlegen=True",
        "oben=False",
        "oben-loeschen=True",
        "datei=False",
        "datei-schreiben=True",
        "paket=unvollstaendig",
    ]


@needs_powershell
def test_a_junction_or_a_missing_folder_is_refused(tmp_path: Path) -> None:
    folder = tmp_path / "pakete"
    folder.mkdir()
    link = tmp_path / "verweis"
    out = _functions(
        tmp_path,
        f'{ME}cmd.exe /c mklink /J "{link}" "{folder}" | Out-Null\n'
        f"[bool](Get-AccessProblem '{link}' $me)\n"
        f"[bool](Get-FolderProblem '{tmp_path / 'fehlt'}' $me)\n",
    )
    assert out.split() == ["True", "True"]


PLAN = {
    "format": 1,
    "enabled": True,
    "due_at": "2026-12-30T19:00:00Z",
    "version": "6.1.0",
    "sha256": SHA,
    "retry": False,
}


@needs_powershell
def test_it_installs_only_at_the_planned_time_and_only_the_planned_package(tmp_path: Path) -> None:
    # (Änderung am Plan, Zustand des Pakets, Zeitpunkt, wird installiert)
    cases: list[tuple[dict[str, object] | str, str, str, bool]] = [
        ({}, "bereit", "2026-12-30T18:59:59Z", False),
        ({}, "bereit", "2026-12-30T19:00:00Z", True),
        ({}, "bereit", "2026-12-30T21:00:00Z", True),
        ({}, "bereit", "2026-12-30T21:00:01Z", False),
        ({"enabled": False}, "bereit", "2026-12-30T19:00:00Z", False),
        ({"enabled": "ja"}, "bereit", "2026-12-30T19:00:00Z", False),
        ({"due_at": None}, "bereit", "2026-12-30T19:00:00Z", False),
        ({"due_at": "morgen"}, "bereit", "2026-12-30T19:00:00Z", False),
        ({"sha256": "b" * 64}, "bereit", "2026-12-30T19:00:00Z", False),
        ({"sha256": ""}, "bereit", "2026-12-30T19:00:00Z", False),
        ({"version": "6.2.0"}, "bereit", "2026-12-30T19:00:00Z", False),
        ({}, "pruefsumme", "2026-12-30T19:00:00Z", False),
        ({"retry": True}, "pruefsumme", "2026-12-30T19:00:00Z", False),
        ({}, "fehlgeschlagen", "2026-12-30T19:00:00Z", False),
        ({"retry": True}, "fehlgeschlagen", "2026-12-30T19:00:00Z", True),
        ("[]", "bereit", "2026-12-30T19:00:00Z", False),
        ("kaputt {", "bereit", "2026-12-30T19:00:00Z", False),
        (json.dumps({**PLAN, "ballast": "x" * 70000}), "bereit", "2026-12-30T19:00:00Z", False),
    ]
    body = ""
    for number, (change, state, now, _) in enumerate(cases):
        plan = change if isinstance(change, str) else json.dumps({**PLAN, **change})
        file = tmp_path / f"plan-{number}.json"
        file.write_text(plan, encoding="utf-8")
        body += (
            f"$package = [ordered]@{{ version = '6.1.0'; sha256 = '{SHA}'; state = '{state}' }}\n"
            f"[bool](Test-Due (Read-Json '{file}') $package (Get-UtcTime '{now}') '')\n"
        )
    # Derselbe Termin ein zweites Mal, auch mit „Erneut versuchen“: nein.
    file = tmp_path / "plan-14.json"
    body += (
        f"$plan = Read-Json '{file}'\n"
        "[bool](Test-Due $plan $package (Get-UtcTime '2026-12-30T19:00:00Z') "
        "(Get-PlanMark $plan))\n"
    )
    out = _functions(tmp_path, body).split()
    assert out == [str(expected) for *_, expected in cases] + ["False"]


@needs_powershell
def test_only_administrative_accounts_are_trusted(tmp_path: Path) -> None:
    domain = "S-1-5-21-1-2-3"
    cases = {
        "S-1-5-18": True,  # SYSTEM
        "S-1-5-32-544": True,  # Administratoren
        f"{domain}-512": True,  # Domänen-Admins
        f"{domain}-519": True,  # Organisations-Admins
        f"{domain}-500": True,  # Administrator
        f"{domain}-1105": True,  # steht in -UpdateWriters
        f"{domain}-1106": False,
        f"{domain}-513": False,  # Domänen-Benutzer
        f"{domain}-51200": False,
        "S-1-1-0": False,  # Jeder
        "S-1-5-11": False,  # Authentifizierte Benutzer
        "S-1-5-19": False,  # LOKALER DIENST, das Konto des Portals
        "S-1-5-32-545": False,  # Benutzer
    }
    body = "".join(f"[bool](Test-TrustedSid '{sid}' @('{domain}-1105'))\n" for sid in cases)
    assert _functions(tmp_path, body).split() == [str(value) for value in cases.values()]


@needs_powershell
def test_deep_folders_are_removed_and_results_are_kept(tmp_path: Path) -> None:
    deep = tmp_path / "auto-update" / "intern" / "neu"
    inner = deep
    for _ in range(12):
        inner = inner / ("ordner" * 5)
    Path(f"\\\\?\\{inner}").mkdir(parents=True)
    Path(f"\\\\?\\{inner}\\datei.txt").write_text("x")
    out = _functions(
        tmp_path,
        f"{ME}Remove-Tree $stageDir\n"
        "Test-Path $stageDir\n"
        "$journal = [pscustomobject]@{ from = '6.0.0'; to = '6.1.0'; sha256 = 'abc';"
        " started_at = 'x'; phase = 'installieren'; attempts = 0 }\n"
        "Set-Result $state $journal 'zurueckgerollt' 'Grund'\n"
        "Set-Result $state $journal 'zurueckgerollt' 'Grund'\n"
        f"$settings = @{{ InstallDirectory = '{tmp_path}'; UpdateDirectory = 'D:\\Pakete' }}\n"
        "Save-Status $settings $state $null '' $null\n"
        "(Read-State).failed.Count\n",
    )
    assert out.split() == ["False", "1"]
    status = json.loads((tmp_path / "auto-update/status/status.json").read_text(encoding="utf-8"))
    assert set(status) == {
        "format",
        "checked_at",
        "directory",
        "directory_problem",
        "installed",
        "package",
        "running",
        "last",
    }
    assert status["package"] is None
    assert status["last"]["result"] == "zurueckgerollt"
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", status["checked_at"])


# --- install.ps1, uninstall.ps1, Paket --------------------------------------------------------

DIRECTORY_START = "if (-not $UpdateDirectory) {"
DIRECTORY_END = "if (-not $SkipIis -and -not $HostName) {"


@needs_powershell
@pytest.mark.parametrize(
    ("directory", "accepted"),
    [
        ("D:\\Pakete", True),
        ("D:\\Pakete\\", True),
        ("\\\\server\\software", True),
        ("\\\\server.firma.example\\software\\infraportal", True),
        ("", True),
        ("Pakete", False),
        ("D:Pakete", False),
        ("D:\\", False),
        ("D:\\Pakete\\..\\Windows", False),
        ("\\\\server", False),
        ("\\\\?\\C:\\Pakete", False),
        ("\\\\.\\C:\\Pakete", False),
    ],
)
def test_the_package_folder_must_be_a_full_path(
    tmp_path: Path, directory: str, accepted: bool
) -> None:
    section = INSTALL[INSTALL.index(DIRECTORY_START) : INSTALL.index(DIRECTORY_END)]
    head = 'param([string] $UpdateDirectory)\n$autoUpdateDir = "C:\\Daten"\n'
    script = _write(tmp_path / "abschnitt.ps1", head + section + 'Write-Output "WEITER"\n')
    out = _powershell(script, "-UpdateDirectory", f"'{directory}'")
    assert out.startswith("WEITER" if accepted else "FEHLER"), out


def test_the_portal_cannot_choose_or_change_what_runs_as_system() -> None:
    """Der Ordner kommt vom Installer; das Konto des Portals darf nur in plan schreiben."""
    block = INSTALL[INSTALL.index("if (-not $SkipAutoUpdate) {") :]
    block = block[: block.index("if ($CertificateThumbprint -and -not $SkipIis) {")]
    grants = re.findall(r'Invoke-Icacls @\((.+?), "/grant:r", "\*\$\{serviceSid\}:(.+?)"\)', block)
    assert grants == [
        ("$autoUpdateDir", "(RX)"),
        ('(Join-Path $autoUpdateDir "status")', "(OI)(CI)RX"),
        ('(Join-Path $autoUpdateDir "plan")', "(OI)(CI)M"),
    ]
    assert "-UserId $sidSystem" in INSTALL
    # Aus dem Plan liest das Skript nur Termin, Version und Prüfsumme.
    assert set(re.findall(r'Get-Field \$Plan "(\w+)"', SCRIPT)) == {
        "enabled",
        "due_at",
        "version",
        "sha256",
        "retry",
    }


def test_the_task_is_part_of_the_package_and_leaves_with_it() -> None:
    assert '"auto-update.ps1"' in BUILD
    assert '"uninstall.ps1", "auto-update.ps1"' in INSTALL
    assert '"$TaskName-update", $TaskName' in UNINSTALL
    # Zuletzt: Nur eine gelungene Installation schreibt die Einstellungen für das nächste Update.
    assert INSTALL.index("# --- 7. Automatisches Update") > INSTALL.index("# --- 6. ")
