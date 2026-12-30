"""Lädt die in pwsh.json festgelegte PowerShell für Linux, prüft die Prüfsumme und entpackt sie.

Nur für das Docker-Image (seit 3.64.0): Der Editor der Anwendung Git prüft PowerShell-Skripte mit
dem Parser von PowerShell (src/infraportal/git/syntax.py). Unter Windows ist powershell.exe da.

Seit 3.69.0 kommt das Modul PSScriptAnalyzer aus psscriptanalyzer.json dazu (Hinweise im Editor,
src/infraportal/git/lint.py): Paket der PowerShell Gallery, gegen den SHA-256 geprüft, entpackt
nach <Zielordner>/Modules/PSScriptAnalyzer ohne die Verwaltungsdateien des NuGet-Pakets und ohne
``compatibility_profiles`` (rund 290 MB, nur für Regeln, die das Portal nicht einschaltet).

Das Windows-Paket bringt nur das Modul mit (``--analyzer``); PowerShell stellt dort der Server.

    python fetch_pwsh.py <Zielordner>
    python fetch_pwsh.py --analyzer <Modulordner>
"""

from __future__ import annotations

import hashlib
import io
import json
import sys
import tarfile
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath

RELEASES = "https://github.com/PowerShell/PowerShell/releases/download"
GALLERY = "https://www.powershellgallery.com/api/v2/package"
_NUGET_FILES = ("_rels/", "package/", "[Content_Types].xml")
_UNUSED = ("compatibility_profiles/",)


def fetch_analyzer(module: Path) -> int:
    """PSScriptAnalyzer in den Ordner ``module``; 1 bei falscher Prüfsumme."""
    pin = json.loads(Path(__file__).with_name("psscriptanalyzer.json").read_text(encoding="utf-8"))
    url = f"{GALLERY}/PSScriptAnalyzer/{pin['version']}"
    with urllib.request.urlopen(url, timeout=300) as response:  # noqa: S310 (feste Adresse)
        data = response.read()
    actual = hashlib.sha256(data).hexdigest()
    if actual != pin["sha256"]:
        print(f"Prüfsumme von {url} stimmt nicht: {actual}", file=sys.stderr)
        return 1
    module.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for item in archive.infolist():
            name = PurePosixPath(item.filename.replace("%20", " "))
            if item.is_dir() or name.is_absolute() or ".." in name.parts:
                continue
            if item.filename.startswith(_NUGET_FILES + _UNUSED) or name.suffix == ".nuspec":
                continue
            path = module.joinpath(*name.parts)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(archive.read(item))
    print(f"PSScriptAnalyzer {pin['version']}: {module}")
    return 0


def archive_url(version: str, kind: str = "linux-x64") -> str:
    """Adresse des offiziellen Archivs; Renovate hebt nur die Version in pwsh.json."""
    return f"{RELEASES}/v{version}/powershell-{version}-{kind}.tar.gz"


def main(target: Path) -> int:
    pin = json.loads(Path(__file__).with_name("pwsh.json").read_text(encoding="utf-8"))
    url = archive_url(pin["version"])
    with urllib.request.urlopen(url, timeout=300) as response:  # noqa: S310 (feste Adresse)
        data = response.read()
    actual = hashlib.sha256(data).hexdigest()
    if actual != pin["sha256"]["linux-x64"]:
        print(f"Prüfsumme von {url} stimmt nicht: {actual}", file=sys.stderr)
        return 1
    target.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        archive.extractall(target, filter="data")
    program = target / "pwsh"
    program.chmod(0o755)
    print(f"PowerShell {pin['version']}: {program}")
    return fetch_analyzer(target / "Modules" / "PSScriptAnalyzer")


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--analyzer":
        sys.exit(fetch_analyzer(Path(sys.argv[2])))
    if len(sys.argv) != 2:
        print(__doc__)
        sys.exit(2)
    sys.exit(main(Path(sys.argv[1])))
