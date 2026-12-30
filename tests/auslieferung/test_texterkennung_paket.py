"""Die Bibliothek der Texterkennung (tesserocr) ist abwählbar und mit Prüfsummen festgelegt.

Sie steht nicht in requirements.txt: Im Windows-Paket liegt sie im eigenen Ordner
``texterkennung``, den ``install.ps1 -SkipOcr`` weglässt und entfernt. Die Tests lesen die
Skripte als Text; die Teile von install.ps1, die ohne IIS und ohne Rechte laufen, führt ein
Test unter Windows PowerShell 5.1 aus.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import tomllib
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).parent.parent.parent
DEPLOY = ROOT / "deploy"
REQUIREMENTS = DEPLOY / "texterkennung" / "requirements.txt"
PIN = json.loads((DEPLOY / "tessdata.json").read_text(encoding="utf-8"))
INSTALL = (DEPLOY / "windows-iis" / "install.ps1").read_text(encoding="utf-8-sig")
BUILD = (DEPLOY / "windows-iis" / "build-package.ps1").read_text(encoding="utf-8-sig")
DOCKERFILE = (DEPLOY / "docker" / "Dockerfile").read_text(encoding="utf-8")
POWERSHELL = (
    Path(os.environ.get("WINDIR", "C:/Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
)
needs_powershell = pytest.mark.skipif(
    not POWERSHELL.is_file() or shutil.which(str(POWERSHELL)) is None,
    reason="Windows PowerShell 5.1 fehlt (nur auf Windows prüfbar)",
)


def _module(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, DEPLOY / f"{name}.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# --- Festlegung -----------------------------------------------------------------------------


def test_the_library_is_pinned_with_hashes_outside_the_required_packages() -> None:
    text = REQUIREMENTS.read_text(encoding="utf-8").replace("\r\n", "\n")
    blocks = [
        block
        for block in text.replace("\\\n", " ").split("\n")
        if block and not block.startswith("#")
    ]
    assert [block.split()[0].split("==")[0] for block in blocks] == ["tesserocr"]
    assert blocks[0].count("--hash=sha256:") > 1
    # Pflicht ist sie nirgends: Das Portal startet ohne sie.
    required = (ROOT / "requirements.txt").read_text(encoding="utf-8").lower()
    assert "tesserocr" not in required
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert "tesserocr" not in json.dumps(project).lower()


def test_the_hash_script_maintains_the_file() -> None:
    hashes = _module("requirements_hashes")
    assert REQUIREMENTS in [file for file, _header in hashes.FILES]
    header = dict(hashes.FILES)[REQUIREMENTS]
    assert REQUIREMENTS.read_text(encoding="utf-8").replace("\r\n", "\n").startswith(header)


def test_the_language_data_is_pinned_by_checksum() -> None:
    assert PIN["repo"] == "tesseract-ocr/tessdata_best"
    assert PIN["url"].startswith("https://")
    assert [entry["file"] for entry in PIN["files"]] == ["deu.traineddata"]
    assert all(re.fullmatch(r"[0-9a-f]{64}", entry["sha256"]) for entry in PIN["files"])


def test_language_data_with_a_wrong_checksum_is_not_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fetch = _module("fetch_tessdata")
    content = b"anderer Inhalt"

    class Answer:
        def __enter__(self) -> Answer:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def read(self) -> bytes:
            return content

    asked: list[str] = []

    def urlopen(url: str, timeout: int) -> Answer:
        asked.append(url)
        return Answer()

    monkeypatch.setattr(fetch.urllib.request, "urlopen", urlopen)
    assert fetch.main(tmp_path / "falsch") == 1
    assert not (tmp_path / "falsch" / "deu.traineddata").exists()
    assert "stimmt nicht" in capsys.readouterr().err
    assert asked == [PIN["url"].format(version=PIN["version"], file="deu.traineddata")]
    # Mit passender Prüfsumme liegt die Datei danach im Zielordner.
    pin = {
        **PIN,
        "files": [{"file": "deu.traineddata", "sha256": hashlib.sha256(content).hexdigest()}],
    }
    pin_file = tmp_path / "tessdata.json"
    pin_file.write_text(json.dumps(pin), encoding="utf-8")
    script = tmp_path / "fetch_tessdata.py"
    script.write_bytes((DEPLOY / "fetch_tessdata.py").read_bytes())
    spec = importlib.util.spec_from_file_location("fetch_copy", script)
    assert spec is not None
    assert spec.loader is not None
    copy = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(copy)
    monkeypatch.setattr(copy.urllib.request, "urlopen", urlopen)
    assert copy.main(tmp_path / "richtig") == 0
    assert (tmp_path / "richtig" / "deu.traineddata").read_bytes() == content


# --- Windows-Paket --------------------------------------------------------------------------


def test_the_package_keeps_the_library_in_its_own_folder() -> None:
    assert '$ocrDir = Join-Path $stage "texterkennung"' in BUILD
    install = BUILD[BUILD.index("$ocrDir = Join-Path") :]
    install = install[: install.index("fetch_tessdata.py")]
    for part in ('"--require-hashes"', '"--only-binary=:all:"', '"--target", $ocrDir'):
        assert part in install, part
    assert r'"deploy\texterkennung\requirements.txt"' in install
    assert r'(Join-Path $ocrDir "tessdata")' in BUILD
    # Das Python des Pakets findet den Ordner; fehlt er auf dem Server, stört der Eintrag nicht.
    assert r'"..\site-packages", "..\texterkennung", "import site"' in BUILD
    # Keine ausführbare Datei, auch nicht aus diesem Ordner.
    assert (
        "Get-ChildItem -Path $sitePackages, $ocrDir, $moduleDir, $drawioDir -Recurse -File"
        ' -Filter "*.exe"' in BUILD
    )
    assert "ocr.find_library('deu')" in BUILD


def test_the_installer_treats_the_library_as_optional() -> None:
    assert re.search(r'\[Alias\("SkipTesseract"\)\]\s+\[switch\] \$SkipOcr', INSTALL)
    assert "$SkipTesseract" not in INSTALL
    # Der Ordner ist kein Pflichtteil des Pakets und läuft nicht in der Schleife der Pflichtordner.
    required = re.search(r"foreach \(\$required in ([^)]*)\)", INSTALL)
    assert required is not None
    assert "texterkennung" not in required.group(1)
    folders = '@("python", "site-packages", "powershell-module", "drawio") + $replacedFolders'
    assert f"foreach ($folder in {folders})" in INSTALL
    block = INSTALL[INSTALL.index('$ocrSource = Join-Path $packageRoot "texterkennung"') :]
    block = block[: block.index('foreach ($file in "install.ps1"')]
    assert "if (-not $SkipOcr -and (Test-Path $ocrSource))" in block
    assert "& robocopy.exe $ocrSource $ocrTarget /MIR" in block
    assert "Remove-Item -Path $ocrTarget -Recurse -Force" in block
    assert 'throw "Der Ordner $ocrTarget ließ sich nicht entfernen."' in block
    template = (DEPLOY / "windows-iis" / "install.config.example.psd1").read_text("utf-8-sig")
    assert "# SkipOcr " in template


def _powershell(script: Path, *arguments: str) -> str:
    run = f"& '{script}' {' '.join(arguments)}"
    call = f"try {{ {run} }} catch {{ 'FEHLER: ' + $_.Exception.Message }}"
    result = subprocess.run(  # noqa: S603 - fester Pfad, eigene Dateien
        [
            str(POWERSHELL),
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-Command",
            call,
        ],
        capture_output=True,
        timeout=120,
        check=False,
    )
    # Windows PowerShell schreibt im Zeichensatz der Konsole: Umlaute zählen hier nicht.
    return result.stdout.decode("ascii", errors="replace").strip()


def _write(path: Path, text: str) -> Path:
    path.write_bytes(text.replace("\r\n", "\n").replace("\n", "\r\n").encode("utf-8-sig"))
    return path


@needs_powershell
def test_the_old_switch_and_old_config_files_still_work(tmp_path: Path) -> None:
    """Parameterblock und Einlesen der Konfigurationsdatei aus install.ps1, unverändert."""
    start = INSTALL.index("[CmdletBinding()]")
    end = INSTALL.index("if (-not $SkipIis -and -not $HostName)")
    script = _write(
        tmp_path / "kopf.ps1", INSTALL[start:end] + 'Write-Output "SkipOcr=$([bool]$SkipOcr)"\n'
    )
    old = _write(tmp_path / "alt.psd1", "@{ SkipTesseract = $true }\n")
    new = _write(tmp_path / "neu.psd1", "@{ SkipOcr = $true }\n")
    unknown = _write(tmp_path / "falsch.psd1", "@{ SkipOcrX = $true }\n")
    assert _powershell(script) == "SkipOcr=False"
    assert _powershell(script, "-SkipOcr") == "SkipOcr=True"
    assert _powershell(script, "-SkipTesseract") == "SkipOcr=True"
    assert _powershell(script, "-ConfigFile", f"'{old}'") == "SkipOcr=True"
    assert _powershell(script, "-ConfigFile", f"'{new}'") == "SkipOcr=True"
    # Direkt übergeben geht vor, auch unter dem neuen Namen gegen den alten in der Datei.
    assert _powershell(script, "-ConfigFile", f"'{old}'", "-SkipOcr:$false") == "SkipOcr=False"
    assert "Unbekannte Einstellung 'SkipOcrX'" in _powershell(script, "-ConfigFile", f"'{unknown}'")


@needs_powershell
def test_deselected_the_installer_removes_an_existing_library(tmp_path: Path) -> None:
    """Der Abschnitt aus install.ps1, der den Ordner kopiert oder entfernt, unverändert."""
    start = INSTALL.index('$ocrSource = Join-Path $packageRoot "texterkennung"')
    end = INSTALL.index('foreach ($file in "install.ps1"')
    head = (
        "param([string] $packageRoot, [string] $InstallDirectory, [switch] $SkipOcr)\n"
        'Set-StrictMode -Version Latest\n$ErrorActionPreference = "Stop"\n'
    )
    script = _write(tmp_path / "abschnitt.ps1", head + INSTALL[start:end])
    package = tmp_path / "paket"
    (package / "texterkennung" / "tessdata").mkdir(parents=True)
    installed = tmp_path / "programm" / "texterkennung"
    for folder in ("tesserocr", "tesserocr.libs", "tessdata"):
        (installed / folder).mkdir(parents=True)
    (installed / "tesserocr.libs" / "tesseract55.dll").write_bytes(b"x")
    (installed / "tessdata" / "deu.traineddata").write_bytes(b"x")
    neighbour = tmp_path / "programm" / "site-packages"
    neighbour.mkdir()
    target = f"'{tmp_path / 'programm'}'"
    out = _powershell(
        script, "-packageRoot", f"'{package}'", "-InstallDirectory", target, "-SkipOcr"
    )
    assert "Texterkennung entfernt" in out
    assert "Texterkennung nicht installiert (-SkipOcr)." in out
    assert not installed.exists()
    assert neighbour.is_dir()
    # Ein zweiter Lauf findet nichts mehr und scheitert nicht.
    out = _powershell(
        script, "-packageRoot", f"'{package}'", "-InstallDirectory", target, "-SkipOcr"
    )
    assert "FEHLER" not in out
    assert "entfernt" not in out
    # Ein Paket ohne den Ordner installiert nichts und räumt ebenfalls auf.
    installed.mkdir()
    out = _powershell(script, "-packageRoot", f"'{tmp_path}'", "-InstallDirectory", target)
    assert "Texterkennung entfernt" in out
    assert not installed.exists()


# --- Docker-Image ---------------------------------------------------------------------------


def test_the_image_installs_the_library_and_keeps_the_program_as_fallback() -> None:
    assert "--require-hashes --only-binary=:all:" in DOCKERFILE
    assert "-r deploy/texterkennung/requirements.txt" in DOCKERFILE
    assert "deploy/fetch_tessdata.py /opt/tessdata" in DOCKERFILE
    assert "COPY --from=build /opt/tessdata /opt/tessdata" in DOCKERFILE
    assert "TESSDATA_PREFIX=/opt/tessdata" in DOCKERFILE
    # Das Programm bleibt: Es liest, was die Bibliothek nicht öffnen kann (unter Linux GIF).
    assert "--no-install-recommends tesseract-ocr tesseract-ocr-deu" in DOCKERFILE
    # Der Bau scheitert, wenn die Bibliothek im Image nicht startet.
    assert "ocr.find_library('deu'); assert found is not None" in DOCKERFILE
    # Die Bibliothek kommt vor dem Entfernen von pip in die venv.
    assert DOCKERFILE.index("deploy/texterkennung/requirements.txt") < DOCKERFILE.index(
        "pip uninstall -y pip"
    )
