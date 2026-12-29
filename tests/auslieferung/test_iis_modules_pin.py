"""URL Rewrite und ARR liegen seit 5.0.0 nicht mehr im Windows-Paket: Ein Skript im Paket lädt sie
bei Microsoft, der Installer prüft sie und richtet sie ein, wenn sie auf dem Server fehlen."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import threading
from collections.abc import Iterator
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent.parent
PIN = json.loads((ROOT / "deploy" / "iis-modules.json").read_text(encoding="utf-8"))
BUILD = (ROOT / "deploy" / "windows-iis" / "build-package.ps1").read_text(encoding="utf-8-sig")
INSTALLER = (ROOT / "deploy" / "windows-iis" / "install.ps1").read_text(encoding="utf-8-sig")
LOADER = ROOT / "deploy" / "windows-iis" / "iis-module-laden.ps1"
POWERSHELL = (
    Path(os.environ.get("WINDIR", "C:/Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
)
needs_powershell = pytest.mark.skipif(
    not POWERSHELL.is_file(), reason="Windows PowerShell 5.1 fehlt (nur auf Windows prüfbar)"
)


def test_pin_lists_rewrite_before_arr() -> None:
    # ARR setzt URL Rewrite voraus, die Reihenfolge ist die der Installation.
    assert [module["globalModule"] for module in PIN["modules"]] == [
        "RewriteModule",
        "ApplicationRequestRouting",
    ]


def test_pin_entries_are_complete() -> None:
    for module in PIN["modules"]:
        assert re.fullmatch(r"[0-9a-f]{64}", module["sha256"])
        assert module["url"].startswith("https://download.microsoft.com/")
        assert module["url"].endswith("/" + module["file"])
        assert module["file"].endswith(".msi")
    assert PIN["signer"].startswith("CN=Microsoft Corporation,")


def test_build_ships_the_loader_but_no_msi() -> None:
    section = BUILD[BUILD.index("# --- IIS-Erweiterungen") : BUILD.index("# --- Prometheus und Al")]
    assert "deploy\\iis-modules.json" in section
    assert '"iis-module-laden.ps1"' in section
    assert '"iis-LIZENZ.txt"' in section
    assert "Invoke-WebRequest" not in section
    assert (ROOT / "deploy" / "windows-iis" / "iis-LIZENZ.txt").is_file()


def test_the_check_lives_in_the_loader_only() -> None:
    loader = LOADER.read_text(encoding="utf-8-sig")
    assert LOADER.read_bytes().startswith(b"\xef\xbb\xbf")
    assert "Get-FileHash" in loader
    assert "Get-AuthenticodeSignature" in loader
    assert "Get-AuthenticodeSignature" not in INSTALLER
    assert "& $iisLoader -CheckOnly" in INSTALLER


def test_installer_does_not_download() -> None:
    assert "Invoke-WebRequest" not in INSTALLER[: INSTALLER.index("# --- 1. Laufende Instanz")]
    for name in PIN["modules"]:
        assert name["url"] not in INSTALLER


def test_installer_sets_up_iis_before_touching_the_portal() -> None:
    step_zero = INSTALLER.index("# --- 0. IIS mit URL Rewrite und ARR")
    assert step_zero < INSTALLER.index("# --- 1. Laufende Instanz stoppen")
    assert "Install-WindowsFeature" in INSTALLER
    assert '"iis-modules.json"' in INSTALLER
    # Fehlende Module und Dateien fallen auf, bevor Windows-Features installiert werden.
    refused = INSTALLER.index("if ($missingFiles.Count -gt 0)")
    assert step_zero < refused < INSTALLER.index("Install-WindowsFeature -Name")
    assert "/qn /norestart" in INSTALLER


def run(script: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - fester Pfad, eigene Dateien
        [
            str(POWERSHELL),
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(script),
            *arguments,
        ],
        capture_output=True,
        text=True,
        encoding="cp850",
        errors="replace",
        timeout=120,
        check=False,
    )


def package(folder: Path, base_url: str = "http://127.0.0.1:9") -> Path:
    """Ein Paketordner mit ``iis``: das echte Skript, dazu Prüfsummen nachgestellter Dateien."""
    iis = folder / "iis"
    iis.mkdir(parents=True)
    (iis / LOADER.name).write_bytes(LOADER.read_bytes())
    modules = [
        {
            **module,
            "url": f"{base_url}/{module['file']}",
            "sha256": hashlib.sha256(module["file"].encode()).hexdigest(),
        }
        for module in PIN["modules"]
    ]
    pin = json.dumps({**PIN, "modules": modules})
    (iis / "iis-modules.json").write_text(pin, encoding="utf-8")
    return iis


@pytest.fixture
def source(tmp_path: Path) -> Iterator[tuple[Path, str]]:
    """Ein lokaler Webserver anstelle von Microsoft: Ordner und Adresse."""
    folder = tmp_path / "quelle"
    folder.mkdir()
    handler = partial(SimpleHTTPRequestHandler, directory=str(folder))
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        yield folder, f"http://127.0.0.1:{server.server_port}"
        server.shutdown()
        thread.join()


@needs_powershell
@pytest.mark.parametrize(
    ("content", "reason"),
    [(b"verfaelscht", r"Pr\S{1,2}fsumme von"), (None, "Signatur von")],
    # Je nach Zeichensatz der Konsole kommt das „ü“ als ein oder zwei Zeichen an.
    ids=["pruefsumme", "signatur"],
)
def test_loader_deletes_what_does_not_match(
    tmp_path: Path, source: tuple[Path, str], content: bytes | None, reason: str
) -> None:
    folder, url = source
    iis = package(tmp_path / "paket", url)
    first = PIN["modules"][0]["file"]
    # Ohne ``content`` passt die Prüfsumme, aber die Datei ist nicht von Microsoft signiert.
    (folder / first).write_bytes(first.encode() if content is None else content)
    target = tmp_path / "ziel"
    result = run(iis / LOADER.name, "-OutputDirectory", str(target))
    assert result.returncode != 0
    assert re.search(reason, result.stderr), result.stderr
    assert list(target.iterdir()) == []


@needs_powershell
def test_server_check_needs_only_the_checksum(tmp_path: Path) -> None:
    """``-CheckOnly`` läuft auch ohne Internet, wo Windows die Signatur nicht immer bestätigt."""
    iis = package(tmp_path / "paket")
    names = [module["file"] for module in PIN["modules"]]
    for name in names:
        (iis / name).write_bytes(name.encode())
    result = run(iis / LOADER.name, "-CheckOnly")
    assert result.returncode == 0, result.stderr
    (iis / names[0]).write_bytes(b"verfaelscht")
    result = run(iis / LOADER.name, "-CheckOnly")
    assert result.returncode != 0
    assert (iis / names[0]).exists()  # nur prüfen, nichts löschen


@needs_powershell
def test_loader_leaves_nothing_after_a_failed_download(
    tmp_path: Path, source: tuple[Path, str]
) -> None:
    iis = package(tmp_path / "paket", source[1])  # der Webserver kennt die Dateien nicht: 404
    assert run(iis / LOADER.name).returncode != 0
    assert sorted(path.name for path in iis.iterdir()) == [LOADER.name, "iis-modules.json"]


def preflight(folder: Path, installed: list[str]) -> subprocess.CompletedProcess[str]:
    """Der Abschnitt von install.ps1 vor der ersten Änderung, mit vorgegebenen Modulen des IIS."""
    start = INSTALLER.index("# Vor allem anderen: Lässt sich etwas nicht installieren")
    block = INSTALLER[start : INSTALLER.index("    # Get-WindowsFeature fragt die Komponenten")]
    names = ", ".join(f"'{name}'" for name in installed)
    script = folder / "test.ps1"
    script.write_text(
        "Set-StrictMode -Version Latest\n$ErrorActionPreference = 'Stop'\n"
        "$SkipIis = $false\n$packageRoot = $PSScriptRoot\n"
        f"function Get-IisModuleNames {{ return @({names}) }}\n"
        f"{block}\n    Write-Host 'WEITER' @($iisToInstall).Count\n}}\n",
        encoding="utf-8-sig",
        newline="",
    )
    return run(script)


@needs_powershell
@pytest.mark.parametrize("with_iis", [True, False])
def test_modules_are_read_without_webadministration(tmp_path: Path, with_iis: bool) -> None:
    """Fehlen die Skriptwerkzeuge des IIS, zählt seine Konfiguration; ohne IIS fehlt alles."""
    if with_iis:
        config = tmp_path / "System32/inetsrv/config/applicationHost.config"
        config.parent.mkdir(parents=True)
        config.write_text(
            "<configuration><system.webServer><globalModules>"
            '<add name="RewriteModule" image="a.dll" />'
            '<add name="ApplicationRequestRouting" image="b.dll" />'
            "</globalModules></system.webServer></configuration>",
            encoding="utf-8",
        )
    start = INSTALLER.index("function Get-IisModuleNames")
    function = INSTALLER[start : INSTALLER.index("# Vor allem anderen: Lässt sich", start)]
    script = tmp_path / "test.ps1"
    script.write_text(
        "Set-StrictMode -Version Latest\n$ErrorActionPreference = 'Stop'\n"
        "function Import-Module { throw 'fehlt' }\n"
        f"{function}\n$env:SystemRoot = $PSScriptRoot\n"
        "$names = @(Get-IisModuleNames)\nWrite-Host $names.Count ($names -join ',')\n",
        encoding="utf-8-sig",
        newline="",
    )
    result = run(script)
    assert result.returncode == 0, result.stderr
    expected = "2 RewriteModule,ApplicationRequestRouting" if with_iis else "0"
    assert result.stdout.strip() == expected


@needs_powershell
def test_installer_asks_for_nothing_when_the_modules_are_there(tmp_path: Path) -> None:
    package(tmp_path)
    both = [module["globalModule"] for module in PIN["modules"]]
    result = preflight(tmp_path, ["StaticFileModule", *both])
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "WEITER 0"


@needs_powershell
@pytest.mark.parametrize("installed", [[], ["RewriteModule"]])
def test_installer_stops_with_the_command_when_files_are_missing(
    tmp_path: Path, installed: list[str]
) -> None:
    iis = package(tmp_path)
    result = preflight(tmp_path, installed)
    assert result.returncode != 0
    assert "WEITER" not in result.stdout
    text = re.sub(r"\s+", "", result.stderr)  # die Konsole bricht Zeilen um
    assert re.sub(r"\s+", "", f'-ExecutionPolicy Bypass -File "{iis / LOADER.name}"') in text
    assert "requestRouter_amd64.msi" in text
    assert ("rewrite_amd64_en-US.msi" in text) == (not installed)


@needs_powershell
def test_installer_refuses_a_wrong_file(tmp_path: Path) -> None:
    iis = package(tmp_path)
    wrong = iis / PIN["modules"][1]["file"]
    wrong.write_bytes(b"verfaelscht")
    result = preflight(tmp_path, ["RewriteModule"])
    assert result.returncode != 0
    assert "WEITER" not in result.stdout
    assert "requestRouter_amd64.msi stimmt nicht" in " ".join(result.stderr.split())
    assert wrong.exists()  # beim Prüfen wird nichts gelöscht
