"""Git: Sprache einer Datei und Syntaxprüfung im Editor (seit 3.64.0).

Die Endung bestimmt die Sprache. Daraus folgen die Farben im Editor (code-editor.js bekommt die
Zuordnung aus ``editor_languages()``, damit sie nur hier steht) und, für einen Teil der Sprachen,
eine Prüfung auf Syntaxfehler. Geprüft wird nur die Form, nie der Inhalt ausgeführt:

- YAML mit PyYAML (nur zusammensetzen, keine Objekte erzeugen: eigene Tags wie ``!reference``
  sind kein Fehler), JSON, TOML und INI mit der Standardbibliothek.
- XML mit expat aus der Standardbibliothek. DTDs mit Entity-Deklarationen gelten als Fehler und
  werden nicht ausgewertet; so bleibt die Prüfung gegen „Billion Laughs“ und externe Entitäten
  geschützt, ohne dass defusedxml nötig ist.
- PowerShell mit dem Parser von PowerShell selbst (``Parser::ParseInput``), in einem eigenen
  Prozess: pwsh, unter Windows ersatzweise powershell.exe. Das Skript wird geparst, nicht
  ausgeführt. Fehlt das Programm, ist die Prüfung „nicht verfügbar“.
- Shell mit ``bash -n``, nur außerhalb von Windows (im Docker-Image vorhanden).
- Python (seit 3.69.0) mit ``ast.parse`` aus der Standardbibliothek: nur geparst, nie
  ausgeführt. Hinweise von pyflakes und PSScriptAnalyzer stehen in ``lint.py``.

Ein Fehler hindert nicht am Speichern; die Seite fragt nach („Trotzdem speichern“).
"""

from __future__ import annotations

import ast
import base64
import configparser
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import tomllib
from dataclasses import dataclass, field
from xml.parsers import expat

import yaml

MAX_PROBLEMS = 50
TIMEOUT = 20
# Höchstens so viele Prüfprozesse gleichzeitig; der Editor prüft nach jeder Tipp-Pause.
_PROCESSES = threading.BoundedSemaphore(2)


@dataclass(frozen=True)
class Language:
    key: str
    label: str
    checks: bool


@dataclass(frozen=True)
class Problem:
    line: int
    column: int
    message: str


@dataclass
class Result:
    language: Language
    available: bool = True
    problems: list[Problem] = field(default_factory=list)
    note: str = ""

    def as_dict(self) -> dict[str, object]:
        return {
            "language": self.language.key,
            "label": self.language.label,
            "available": self.available,
            "note": self.note,
            "problems": [
                {"line": p.line, "column": p.column, "message": p.message} for p in self.problems
            ],
        }


_LANGUAGES = {
    "yaml": Language("yaml", "YAML", True),
    "powershell": Language("powershell", "PowerShell", True),
    "json": Language("json", "JSON", True),
    "xml": Language("xml", "XML", True),
    "toml": Language("toml", "TOML", True),
    "ini": Language("ini", "INI", True),
    "shell": Language("shell", "Shell", True),
    "python": Language("python", "Python", True),
    "markdown": Language("markdown", "Markdown", False),
    "sql": Language("sql", "SQL", False),
    "batch": Language("batch", "Batch", False),
}
_EXTENSIONS = {
    "yml": "yaml", "yaml": "yaml",
    "ps1": "powershell", "psm1": "powershell", "psd1": "powershell",
    "json": "json",
    "xml": "xml", "config": "xml", "ps1xml": "xml", "xaml": "xml", "xsd": "xml", "xsl": "xml",
    "xslt": "xml", "csproj": "xml", "props": "xml", "targets": "xml", "resx": "xml",
    "nuspec": "xml",
    "toml": "toml",
    "ini": "ini",
    "sh": "shell", "bash": "shell",
    "py": "python",
    "md": "markdown", "markdown": "markdown",
    "sql": "sql",
    "bat": "batch", "cmd": "batch",
}  # fmt: skip


def language_for(name: str) -> Language | None:
    """Die Sprache nach der Endung des Dateinamens; None für alles andere."""
    base = name.replace("\\", "/").rsplit("/", 1)[-1]
    if "." not in base:
        return None
    key = _EXTENSIONS.get(base.rsplit(".", 1)[-1].lower())
    return _LANGUAGES[key] if key else None


def editor_languages() -> str:
    """Endung → Sprache und je Sprache Name und Prüfbarkeit, als JSON für den Editor."""
    languages = {
        key: {"label": lang.label, "checks": lang.checks} for key, lang in _LANGUAGES.items()
    }
    data = {"extensions": _EXTENSIONS, "languages": languages}
    return json.dumps(data, separators=(",", ":"), sort_keys=True)


# --- Prüfungen ---------------------------------------------------------------------------------


def _yaml(text: str) -> list[Problem]:
    # Bewusst der Python-Lader: Der C-Lader setzt verschachtelte Knoten ohne Rekursionsgrenze
    # zusammen; tiefe Schachtelung endet hier als RecursionError statt im Absturz.
    try:
        for _ in yaml.compose_all(text, Loader=yaml.SafeLoader):
            pass
    except yaml.MarkedYAMLError as exc:
        mark = exc.problem_mark or exc.context_mark
        message = exc.problem or exc.context or "Syntaxfehler"
        if exc.context and exc.problem:
            message = f"{exc.problem} ({exc.context})"
        line, column = (mark.line + 1, mark.column + 1) if mark else (1, 1)
        return [Problem(line, column, message)]
    except yaml.YAMLError as exc:
        return [Problem(1, 1, str(exc).splitlines()[0] if str(exc) else "Syntaxfehler")]
    return []


def _json(text: str) -> list[Problem]:
    try:
        json.loads(text)
    except json.JSONDecodeError as exc:
        return [Problem(exc.lineno, exc.colno, exc.msg)]
    return []


class _EntityError(Exception):
    pass


def _xml(text: str) -> list[Problem]:
    parser = expat.ParserCreate()
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)

    def refuse(*_args: object) -> None:
        raise _EntityError

    parser.EntityDeclHandler = refuse
    try:
        parser.Parse(text, True)
    except _EntityError:
        return [
            Problem(
                parser.CurrentLineNumber,
                parser.CurrentColumnNumber + 1,
                "Entity-Deklaration in der DTD; solche Dateien prüft das Portal nicht.",
            )
        ]
    except expat.ExpatError as exc:
        return [Problem(exc.lineno, exc.offset + 1, expat.errors.messages[exc.code])]
    return []


def _toml(text: str) -> list[Problem]:
    try:
        tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        return [Problem(exc.lineno, exc.colno, exc.msg)]
    return []


def _ini(text: str) -> list[Problem]:
    parser = configparser.ConfigParser(
        interpolation=None, strict=True, allow_no_value=True, comment_prefixes=("#", ";")
    )
    parser.optionxform = str  # type: ignore[assignment,method-assign]
    try:
        parser.read_string(text)
    except configparser.MissingSectionHeaderError as exc:
        return [Problem(exc.lineno, 1, "Eintrag vor dem ersten Abschnitt ([Name])")]
    except configparser.DuplicateSectionError as exc:
        return [Problem(exc.lineno or 1, 1, f"Abschnitt [{exc.section}] doppelt")]
    except configparser.DuplicateOptionError as exc:
        return [Problem(exc.lineno or 1, 1, f"Schlüssel {exc.option!r} in [{exc.section}] doppelt")]
    except configparser.ParsingError as exc:
        return [Problem(line, 1, "Zeile nicht lesbar") for line, _ in exc.errors]
    except configparser.Error as exc:
        return [Problem(1, 1, exc.message)]
    return []


def _python(text: str) -> list[Problem]:
    try:
        ast.parse(text)
    except SyntaxError as exc:
        return [Problem(exc.lineno or 1, exc.offset or 1, exc.msg)]
    except ValueError:
        return [Problem(1, 1, "Die Datei enthält ein Nullzeichen.")]
    return []


_PS_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$raw = [Convert]::FromBase64String([Console]::In.ReadToEnd().Trim())
$text = [Text.Encoding]::UTF8.GetString($raw)
$tokens = $null; $errors = $null
[void][System.Management.Automation.Language.Parser]::ParseInput($text, [ref]$tokens, [ref]$errors)
$list = @($errors | ForEach-Object {
  @{ l = $_.Extent.StartLineNumber; c = $_.Extent.StartColumnNumber; m = $_.Message } })
$json = ConvertTo-Json -InputObject $list -Compress
[Console]::Out.Write([Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($json)))
"""


def powershell_program() -> str | None:
    """pwsh, unter Windows ersatzweise powershell.exe; None, wenn keines da ist."""
    found = shutil.which("pwsh")
    if found is None and os.name == "nt":
        found = shutil.which("powershell")
    return found


_HOME_LOCK = threading.Lock()
_home: str | None = None


def _private_home() -> str:
    """Eigener, beschreibbarer Ordner als HOME für pwsh (seit 3.64.1).

    pwsh legt beim Start Ordner unter HOME an (.cache, .local) und bricht ab, wenn das nicht
    geht. Im Docker-Image ist HOME ``/nonexistent`` auf einem schreibgeschützten Dateisystem;
    beschreibbar ist dort nur /tmp. Einmal je Prozess angelegt, nur für den Dienst lesbar.
    """
    global _home
    with _HOME_LOCK:
        if _home is None or not os.path.isdir(_home):
            _home = tempfile.mkdtemp(prefix="infraportal-pwsh-")
        return _home


def _environment(posix: bool = os.name != "nt") -> dict[str, str]:
    env = dict(os.environ)
    env.update(POWERSHELL_TELEMETRY_OPTOUT="1", POWERSHELL_UPDATECHECK="Off")
    if posix:
        # Der Parser braucht keine Sprachdaten; ohne ICU startet pwsh nur so.
        env["DOTNET_SYSTEM_GLOBALIZATION_INVARIANT"] = "1"
        env["HOME"] = _private_home()
    return env


def _run(command: list[str], data: bytes) -> subprocess.CompletedProcess[bytes] | None:
    """Ein Prüfprogramm mit begrenzter Zeit; None bei Zeitüberschreitung oder Überlast."""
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


def _powershell(text: str, result: Result) -> None:
    program = powershell_program()
    if program is None:
        result.available = False
        result.note = "Auf diesem Server gibt es kein PowerShell; die Prüfung entfällt."
        return
    encoded = base64.b64encode(_PS_SCRIPT.encode("utf-16-le")).decode("ascii")
    command = [program, "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded]
    done = _run(command, base64.b64encode(text.encode("utf-8")))
    try:
        if done is None or done.returncode != 0:
            raise ValueError
        found = json.loads(base64.b64decode(done.stdout.strip()).decode("utf-8"))
    except ValueError:
        result.available = False
        result.note = "Die PowerShell-Prüfung lief nicht durch."
        return
    result.problems = [
        Problem(int(item["l"]), int(item["c"]), str(item["m"])) for item in found or []
    ]


_BASH_LINE = re.compile(r"line (\d+): (.+)")


def _shell(text: str, result: Result) -> None:
    program = shutil.which("bash") if os.name != "nt" else None
    if program is None:
        result.available = False
        result.note = "Shell-Skripte prüft nur das Portal im Docker-Betrieb (bash -n)."
        return
    done = _run([program, "-n"], text.encode("utf-8"))
    if done is None:
        result.available = False
        result.note = "Die Shell-Prüfung lief nicht durch."
        return
    for line in done.stderr.decode("utf-8", "replace").splitlines():
        match = _BASH_LINE.search(line)
        if match:
            result.problems.append(Problem(int(match.group(1)), 1, match.group(2)))
    if done.returncode != 0 and not result.problems:
        result.problems.append(Problem(1, 1, "Syntaxfehler"))


_CHECKS = {
    "yaml": _yaml,
    "json": _json,
    "xml": _xml,
    "toml": _toml,
    "ini": _ini,
    "python": _python,
}


def check(name: str, text: str) -> Result | None:
    """Prüft ``text`` nach der Sprache von ``name``; None, wenn es dafür keine Prüfung gibt."""
    language = language_for(name)
    if language is None or not language.checks:
        return None
    result = Result(language)
    text = text.replace("\r\n", "\n")
    try:
        if language.key == "powershell":
            _powershell(text, result)
        elif language.key == "shell":
            _shell(text, result)
        else:
            result.problems = _CHECKS[language.key](text)
    except RecursionError:
        result.problems = [Problem(1, 1, "Zu tief verschachtelt, um es zu prüfen.")]
    result.problems = sorted(result.problems, key=lambda p: (p.line, p.column))[:MAX_PROBLEMS]
    return result
