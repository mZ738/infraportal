"""Git: Hinweise eines Linters im Editor (seit 3.69.0), nur als Warnung.

PSScriptAnalyzer und pyflakes warnen nur. Die
Syntaxprüfung (``syntax.py``) bleibt, wie sie ist; die Hinweise hier hindern nie am Speichern.

- **PowerShell** mit PSScriptAnalyzer (Microsoft, MIT): ``Invoke-ScriptAnalyzer
  -ScriptDefinition`` in pwsh, unter Windows ersatzweise powershell.exe. Das Skript wird
  analysiert, nicht ausgeführt. Docker-Image und Windows-Paket bringen das Modul mit
  (``deploy/psscriptanalyzer.json``): im Image bei pwsh, unter Windows im Ordner
  ``powershell-module`` neben ``site-packages``. Fehlt er, gilt ein auf dem Server installiertes
  Modul, sonst „nicht verfügbar“.
- **Python** mit pyflakes (PyCQA, MIT) im Prozess des Portals: ungenutzte Importe und
  Variablen, undefinierte Namen und Ähnliches. Bis 3.70.x lief hier ruff als eigenes Programm;
  pyflakes ist reines Python und braucht keine ausführbare Datei im Paket.

Ein Lauf von PSScriptAnalyzer dauert einige Sekunden (Start von pwsh, Laden des Moduls); der
Editor fragt die Hinweise deshalb seltener ab als die Syntax. Höchstens zwei Läufe gleichzeitig.
"""

from __future__ import annotations

import ast
import base64
import json
import os
import subprocess
import threading
from dataclasses import dataclass, field
from pathlib import Path

from pyflakes import checker as pyflakes_checker

from .syntax import _environment, language_for, powershell_program

TIMEOUT = 40
MAX_HINTS = 100
_PROCESSES = threading.BoundedSemaphore(2)
BUNDLED_MODULE = (
    Path(__file__).resolve().parents[3] / "powershell-module/PSScriptAnalyzer/PSScriptAnalyzer.psd1"
)
"""Das Modul des Windows-Pakets, neben ``site-packages``. Im Image und im Quellcode fehlt es."""
TOOLS = {"powershell": "PSScriptAnalyzer", "python": "pyflakes"}

_PS_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$raw = [Convert]::FromBase64String([Console]::In.ReadToEnd().Trim())
$text = [Text.Encoding]::UTF8.GetString($raw)
if ($bundled) { Import-Module -Name $bundled }
elseif (Get-Module -ListAvailable -Name PSScriptAnalyzer) { Import-Module PSScriptAnalyzer }
else { [Console]::Out.Write('-'); exit 0 }
$found = Invoke-ScriptAnalyzer -ScriptDefinition $text |
  Where-Object { $_.Severity -ne 'ParseError' }
$list = @($found | ForEach-Object {
  @{ l = $_.Line; c = $_.Column; r = $_.RuleName; s = "$($_.Severity)"; m = $_.Message } })
$json = ConvertTo-Json -InputObject $list -Compress
[Console]::Out.Write([Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($json)))
"""


@dataclass(frozen=True)
class Hint:
    line: int
    column: int
    rule: str
    message: str


@dataclass
class Hints:
    tool: str
    available: bool = True
    hints: list[Hint] = field(default_factory=list)
    note: str = ""

    def as_dict(self) -> dict[str, object]:
        return {
            "tool": self.tool,
            "available": self.available,
            "note": self.note,
            "hints": [
                {"line": h.line, "column": h.column, "rule": h.rule, "message": h.message}
                for h in self.hints
            ],
        }


def _run(command: list[str], data: bytes) -> subprocess.CompletedProcess[bytes] | None:
    if not _PROCESSES.acquire(timeout=TIMEOUT):
        return None
    try:
        return subprocess.run(  # noqa: S603 (feste Befehle, Text nur über stdin)
            command,
            input=data,
            capture_output=True,
            timeout=TIMEOUT,
            env=_environment(),
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    finally:
        _PROCESSES.release()


def _script() -> str:
    """Das Prüfskript mit dem Pfad des mitgelieferten Moduls, leer ohne eines."""
    path = str(BUNDLED_MODULE) if BUNDLED_MODULE.is_file() else ""
    return "$bundled = '" + path.replace("'", "''") + "'\n" + _PS_SCRIPT


def _powershell(text: str, result: Hints) -> None:
    program = powershell_program()
    if program is None:
        result.available, result.note = False, "Auf diesem Server gibt es kein PowerShell."
        return
    encoded = base64.b64encode(_script().encode("utf-16-le")).decode("ascii")
    command = [program, "-NoLogo", "-NoProfile", "-NonInteractive"]
    if os.name == "nt":
        # Vorgabe von Windows Server. Auf Windows-Clients gilt „Restricted“, dann lädt Windows
        # PowerShell 5.1 kein Modul. Nur für diesen Prozess; Gruppenrichtlinien gehen vor.
        command += ["-ExecutionPolicy", "RemoteSigned"]
    command += ["-EncodedCommand", encoded]
    done = _run(command, base64.b64encode(text.encode("utf-8")))
    output = done.stdout.strip() if done is not None else b""
    if done is not None and done.returncode == 0 and output == b"-":
        result.available = False
        result.note = "PSScriptAnalyzer ist auf diesem Server nicht installiert."
        return
    try:
        if done is None or done.returncode != 0:
            raise ValueError
        found = json.loads(base64.b64decode(output).decode("utf-8"))
    except ValueError:
        result.available, result.note = False, "PSScriptAnalyzer lief nicht durch."
        return
    result.hints = [
        Hint(int(item["l"] or 1), int(item["c"] or 1), str(item["r"]), str(item["m"]))
        for item in found or []
    ]


def _python(text: str, result: Hints) -> None:
    try:
        tree = ast.parse(text, filename="datei.py")
    except (SyntaxError, ValueError):
        # Syntaxfehler meldet schon die Syntaxprüfung.
        return
    except RecursionError:
        result.available, result.note = False, "pyflakes lief nicht durch."
        return
    try:
        found = pyflakes_checker.Checker(tree, filename="datei.py").messages
    except RecursionError:
        result.available, result.note = False, "pyflakes lief nicht durch."
        return
    result.hints = [
        Hint(
            int(message.lineno or 1),
            int(getattr(message, "col", 0) or 0) + 1,
            type(message).__name__,
            str(message.message % message.message_args),
        )
        for message in found
    ]


def lint(name: str, text: str) -> Hints | None:
    """Hinweise für ``text`` nach der Sprache von ``name``; None ohne Linter für die Sprache."""
    language = language_for(name)
    if language is None or language.key not in TOOLS:
        return None
    result = Hints(TOOLS[language.key])
    text = text.replace("\r\n", "\n")
    if language.key == "powershell":
        _powershell(text, result)
    else:
        _python(text, result)
    result.hints = sorted(result.hints, key=lambda h: (h.line, h.column))[:MAX_HINTS]
    return result
