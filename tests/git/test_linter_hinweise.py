"""Hinweise von PSScriptAnalyzer und pyflakes im Editor (3.69.0), nur als Warnung.

Linting mit PSScriptAnalyzer und Python-Prüfung nur als Warnung; seit 3.71.0 prüft pyflakes
statt ruff (keine zusätzliche exe im Windows-Paket). PowerShell
läuft hier mit einem nachgebauten Prozess; PSScriptAnalyzer selbst prüft das Docker-Image beim
Bau (Dockerfile) und bei Bedarf ``test_echter_psscriptanalyzer``.
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.git import lint as lint_module
from infraportal.git.lint import lint
from infraportal.git.syntax import check

from .test_seiten import World, as_user, create, world  # noqa: F401 (Fixture)


def test_python_wird_geparst_nicht_ausgefuehrt(tmp_path: Path) -> None:
    marker = tmp_path / "ausgefuehrt"
    text = f"open({str(marker)!r}, 'w').write('x')\n"
    result = check("skript.py", text)
    assert result is not None
    assert result.problems == []
    assert not marker.exists()
    broken = check("skript.py", "def f(:\n    pass\n")
    assert broken is not None
    assert broken.problems
    assert broken.problems[0].line == 1


def test_pyflakes_meldet_hinweise() -> None:
    result = lint("skript.py", "import os\nx = 1\nprint(y)\n")
    assert result is not None
    assert result.tool == "pyflakes"
    assert result.available, result.note
    found = [(h.line, h.column, h.rule) for h in result.hints]
    assert (1, 1, "UnusedImport") in found
    assert (3, 7, "UndefinedName") in found
    assert "'os' imported but unused" in [h.message for h in result.hints]
    # Syntaxfehler meldet nur die Syntaxprüfung, nicht noch einmal der Linter.
    broken = lint("skript.py", "def f(:\n")
    assert broken is not None
    assert broken.available
    assert broken.hints == []


def test_pyflakes_fuehrt_nichts_aus_und_startet_kein_programm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Seit 3.71.0 läuft der Python-Linter im Prozess: Er liest nur den Syntaxbaum und startet
    kein Programm (bis 3.70.2 lief dafür ruff als eigenes Programm)."""

    def run(command: list[str], data: bytes) -> None:
        raise AssertionError("Für Python darf kein Programm starten")

    monkeypatch.setattr(lint_module, "_run", run)
    marker = tmp_path / "ausgefuehrt"
    result = lint("skript.py", f"import os\nopen({str(marker)!r}, 'w').write('x')\n")
    assert result is not None
    assert result.available
    assert not marker.exists()


def test_pyflakes_uebersteht_zu_tief_geschachtelten_text() -> None:
    result = lint("skript.py", "x = " + "(" * 5000 + "1" + ")" * 5000 + "\n")
    assert result is not None
    assert result.hints == []


def test_laufzeit_haengt_nicht_an_ruff() -> None:
    """Keine zusätzliche exe: ruff brachte in 3.70.1 und 3.70.2
    ruff.exe ins Windows-Paket; es bleibt Werkzeug der Entwicklung."""
    root = Path(__file__).resolve().parents[2]
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    runtime = [entry.split("==")[0].lower() for entry in project["dependencies"]]
    assert "ruff" not in runtime
    assert "pyflakes" in runtime
    pinned = (root / "requirements.txt").read_text(encoding="utf-8")
    assert "\nruff==" not in pinned
    assert "\npyflakes==" in pinned


def test_windows_paket_ohne_exe_aus_abhaengigkeiten() -> None:
    """Seit 3.71.0: Der Paketbau entfernt site-packages\\bin wieder ganz und bricht ab, wenn
    eine Abhängigkeit eine ausführbare Datei mitbringt. Seit 4.12.0 gilt das auch für den
    Ordner der Texterkennung."""
    root = Path(__file__).resolve().parents[2]
    script = (root / "deploy/windows-iis/build-package.ps1").read_text(encoding="utf-8-sig")
    assert "ruff.exe" not in script.replace("blieb darin ruff.exe", "")
    assert '-Filter "bin" | Remove-Item -Recurse -Force' in script
    assert 'throw "Ausfuehrbare Dateien in site-packages, texterkennung,' in script


def test_andere_sprachen_haben_keinen_linter() -> None:
    assert lint("a.yml", "a: 1\n") is None
    assert lint("liesmich", "text") is None


def _fake(stdout: bytes, returncode: int = 0):
    def run(command: list[str], data: bytes) -> subprocess.CompletedProcess[bytes]:
        assert base64.b64decode(data).decode("utf-8") == "Write-Host 1\n"
        return subprocess.CompletedProcess(command, returncode, stdout, b"")

    return run


def test_psscriptanalyzer_ergebnis_und_fehlendes_modul(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lint_module, "powershell_program", lambda: "pwsh")
    found = [{"l": 1, "c": 1, "r": "PSAvoidUsingWriteHost", "s": "Warning", "m": "Write-Host"}]
    payload = base64.b64encode(json.dumps(found).encode("utf-8"))
    monkeypatch.setattr(lint_module, "_run", _fake(payload))
    result = lint("a.ps1", "Write-Host 1\r\n")
    assert result is not None
    assert result.tool == "PSScriptAnalyzer"
    assert [(h.line, h.rule, h.message) for h in result.hints] == [
        (1, "PSAvoidUsingWriteHost", "Write-Host")
    ]

    monkeypatch.setattr(lint_module, "_run", _fake(b"-"))
    missing = lint("a.ps1", "Write-Host 1\n")
    assert missing is not None
    assert not missing.available
    assert missing.note == "PSScriptAnalyzer ist auf diesem Server nicht installiert."

    monkeypatch.setattr(lint_module, "_run", _fake(b"", 1))
    failed = lint("a.ps1", "Write-Host 1\n")
    assert failed is not None
    assert failed.note == "PSScriptAnalyzer lief nicht durch."


def test_mitgeliefertes_modul_geht_vor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Windows-Paket: das Modul neben site-packages, sonst ein installiertes. Ein Hochkomma im
    Pfad darf das Prüfskript nicht verändern."""
    module = tmp_path / "O'Portal" / "PSScriptAnalyzer.psd1"
    monkeypatch.setattr(lint_module, "BUNDLED_MODULE", module)
    assert lint_module._script().startswith("$bundled = ''\n")
    module.parent.mkdir()
    module.write_text("", encoding="utf-8")
    first = lint_module._script().splitlines()[0]
    assert first == "$bundled = '" + str(module).replace("'", "''") + "'"


def test_windows_paket_bringt_das_modul_mit() -> None:
    root = Path(__file__).resolve().parents[2]
    build = (root / "deploy/windows-iis/build-package.ps1").read_text(encoding="utf-8-sig")
    install = (root / "deploy/windows-iis/install.ps1").read_text(encoding="utf-8-sig")
    assert '$moduleDir = Join-Path $stage "powershell-module"' in build
    assert '"--analyzer", (Join-Path $moduleDir "PSScriptAnalyzer")' in build
    assert "-Path $sitePackages, $ocrDir, $moduleDir, $drawioDir -Recurse" in build
    assert install.count('"powershell-module"') == 2
    parts = lint_module.BUNDLED_MODULE.parts[-3:]
    assert parts == ("powershell-module", "PSScriptAnalyzer", "PSScriptAnalyzer.psd1")


def test_pruefen_mit_lint_liefert_nur_hinweise(world: tuple[TestClient, World]) -> None:  # noqa: F811
    client, _ = world
    token = as_user(client, "anna")
    create(client, token)
    check_form = {"csrf_token": token, "content": "import os\n", "filename": "a.py", "lint": "1"}
    answer = client.post("/git/r/skripte/check", data=check_form).json()
    assert answer["tool"] == "pyflakes"
    assert "UnusedImport" in {hint["rule"] for hint in answer["hints"]}
    assert "problems" not in answer
    plain = client.post("/git/r/skripte/check", data={**check_form, "lint": ""}).json()
    assert plain["label"] == "Python"
    assert plain["problems"] == []
    other = client.post("/git/r/skripte/check", data={**check_form, "filename": "a.md"}).json()
    assert other == {"tool": "", "available": False, "note": "", "hints": []}


@pytest.mark.skipif(
    not os.environ.get("PSSA_MODULE_PATH") or shutil.which("pwsh") is None,
    reason="nur mit pwsh und PSSA_MODULE_PATH (Ordner mit dem Modul PSScriptAnalyzer)",
)
def test_echter_psscriptanalyzer(monkeypatch: pytest.MonkeyPatch) -> None:
    path = os.environ["PSSA_MODULE_PATH"]
    monkeypatch.setenv("PSModulePath", path + os.pathsep + os.environ.get("PSModulePath", ""))  # noqa: SIM112
    result = lint("a.ps1", "function f { $x = 1; Write-Host 'a'; gci }\n")
    assert result is not None
    assert result.available, result.note
    rules = {h.rule for h in result.hints}
    assert {"PSAvoidUsingWriteHost", "PSAvoidUsingCmdletAliases"} <= rules
