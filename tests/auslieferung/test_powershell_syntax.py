"""Alle PowerShell-Skripte müssen unter Windows PowerShell 5.1 parsen (seit 1.37.1).

Anlass: 1.37.0 lieferte system-abfrage.ps1 mit einem Komma nach ``-f`` im Argument von ``.Add()``
aus; Windows PowerShell 5.1 las es als Trennzeichen der Methodenargumente und brach ab, bevor
das Skript lief. Auf den Servern läuft 5.1, der Abfrageblock im Portal ebenfalls (über WinRM).
Der Test läuft nur, wo Windows PowerShell vorhanden ist, also auf Windows.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent.parent
POWERSHELL = (
    Path(os.environ.get("WINDIR", "C:/Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
)
SCRIPTS = sorted(
    path
    for folder in (ROOT / "deploy", ROOT / "src")
    for path in folder.rglob("*.ps1")
    if not any(part in {".venv", "dist", "build"} for part in path.parts)
)


@pytest.mark.skipif(
    not POWERSHELL.is_file() or shutil.which(str(POWERSHELL)) is None,
    reason="Windows PowerShell 5.1 fehlt (nur auf Windows prüfbar)",
)
@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.relative_to(ROOT).as_posix())
def test_script_parses_in_windows_powershell(script: Path) -> None:
    command = (
        "$e = $null; [void][System.Management.Automation.Language.Parser]::ParseFile("
        f"'{script}', [ref]$null, [ref]$e); "
        "$e | ForEach-Object { '{0}:{1} {2}' -f $_.Extent.StartLineNumber,"
        " $_.Extent.StartColumnNumber, $_.Message }"
    )
    result = subprocess.run(  # noqa: S603 - fester Pfad, eigene Dateien
        [str(POWERSHELL), "-NoProfile", "-NonInteractive", "-Command", command],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "", result.stdout


def test_the_list_of_scripts_is_not_empty() -> None:
    names = {path.name for path in SCRIPTS}
    assert {"system-abfrage.ps1", "abfrage.ps1", "install.ps1"} <= names


def test_the_package_build_needs_powershell_7() -> None:
    """Seit 3.39.3: Windows PowerShell 5.1 entpackt das Grafana-ZIP nicht (Pfade über 259 Zeichen).
    install.ps1 läuft auf den Servern und bleibt bei 5.1."""
    for name in ("deploy/windows-iis/build-package.ps1", "deploy/release-local.ps1"):
        first = (ROOT / name).read_text(encoding="utf-8-sig").splitlines()[0]
        assert first == "#Requires -Version 7.0", name
    install = (ROOT / "deploy/windows-iis/install.ps1").read_text(encoding="utf-8-sig")
    assert install.splitlines()[0] == "#Requires -Version 5.1"


def test_install_reads_optional_job_fields_safely() -> None:
    """3.50.0 las ``$job.Log`` im strikten Modus; dem Eintrag von Grafana fehlt das Feld, und
    install.ps1 brach dort ab. Nur der Parser prüft die Skripte, er findet so etwas nicht."""
    install = (ROOT / "deploy/windows-iis/install.ps1").read_text(encoding="utf-8-sig")
    assert "Set-StrictMode -Version Latest" in install
    assert "if ($job.Log)" not in install
    assert 'if ($job.ContainsKey("Log"))' in install
