"""Ein Update hält die Programme des Monitorings nur an, wenn es sie ersetzt.

Die Abschnitte von ``install.ps1`` und ``auto-update.ps1`` laufen hier unverändert unter Windows
PowerShell 5.1; Befehle der Aufgabenplanung sind durch Funktionen ersetzt. Mit den echten
Programmen und Aufgaben prüft es der Job „Windows-Paket & IIS-Test“ in ci.yml: Die Prozessnummern
bleiben über ein Update gleich.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from .test_auto_update import SCRIPT, _functions
from .test_install_gesperrte_dateien import END, HEAD, START
from .test_texterkennung_paket import BUILD, INSTALL, _powershell, _write, needs_powershell

FILES = {
    "starter": "python.exe",
    "prometheus": "prometheus.exe",
    "alertmanager": "alertmanager.exe",
    "blackbox_exporter": "blackbox_exporter.exe",
    "grafana": "bin/grafana.exe",
}
STAND = {name: {"version": "1.0", "stand": f"stand-{name}"} for name in FILES}


def _monitoring(folder: Path, stand: object = None, program: Path | None = None) -> Path:
    for name, file in FILES.items():
        path = folder / name / file
        path.parent.mkdir(parents=True, exist_ok=True)
        if program:
            shutil.copy2(program, path)
        else:
            path.write_text(name)
    (folder / "programme.json").write_text(json.dumps(STAND if stand is None else stand))
    return folder


def _changed(name: str) -> dict[str, dict[str, str]]:
    return {**STAND, name: {"version": "1.1", "stand": "neu"}}


def test_both_scripts_decide_the_same_way() -> None:
    def block(text: str) -> str:
        text = text.replace("\r\n", "\n")
        start = text.index("function Read-ProgramStand")
        return text[start : text.index("\n}\n", text.index("function Get-KeptPrograms"))]

    assert block(INSTALL) == block(SCRIPT)


def test_the_package_brings_the_starter_and_the_list() -> None:
    assert '"src\\infraportal\\runlogged.py") -Destination $starterDir' in BUILD
    assert '"programme.json"' in BUILD
    assert '"monitoring\\programme.json", "monitoring\\starter\\python.exe"' in INSTALL
    # Der Starter läuft allein: nur Importe aus der Standardbibliothek, keine aus dem Portal.
    source = (Path(__file__).parents[2] / "src/infraportal/runlogged.py").read_text("utf-8")
    assert "infraportal" not in "".join(
        line for line in source.splitlines() if line.lstrip().startswith(("import ", "from "))
    )


@needs_powershell
def test_only_equal_programs_with_an_equal_starter_are_kept(tmp_path: Path) -> None:
    installed = _monitoring(tmp_path / "alt")
    cases = {
        "gleich": STAND,
        "prometheus": _changed("prometheus"),
        "starter": _changed("starter"),
        "leer": {name: {"version": "", "stand": ""} for name in FILES},
        "falsch": ["kein", "Objekt"],
    }
    body = ""
    for name, stand in cases.items():
        folder = _monitoring(tmp_path / name, stand)
        body += (
            f"Write-Output \"{name}=$(@(Get-KeptPrograms '{installed}' '{folder}') -join ',')\"\n"
        )
    missing = _monitoring(tmp_path / "ohne-datei")
    (missing / "grafana/bin/grafana.exe").unlink()
    body += f"Write-Output \"fehlt=$(@(Get-KeptPrograms '{missing}' '{installed}') -join ',')\"\n"
    (tmp_path / "ohne").mkdir()
    body += (
        f"Write-Output \"neu=$(@(Get-KeptPrograms '{tmp_path / 'ohne'}' '{installed}').Count)\"\n"
    )
    out = dict(line.split("=") for line in _functions(tmp_path, body).splitlines())
    assert out == {
        "gleich": "prometheus,alertmanager,blackbox_exporter,grafana",
        "prometheus": "alertmanager,blackbox_exporter,grafana",
        "starter": "",
        "leer": "",
        "falsch": "",
        "fehlt": "prometheus,alertmanager,blackbox_exporter",
        "neu": "0",
    }


@needs_powershell
def test_the_installer_ends_only_what_it_replaces(tmp_path: Path) -> None:
    ping = Path(os.environ.get("WINDIR", "C:/Windows")) / "System32" / "ping.exe"
    program = tmp_path / "portal"
    monitoring = _monitoring(program / "monitoring", program=ping)
    _monitoring(tmp_path / "portal-paket" / "monitoring", _changed("alertmanager"))
    section = INSTALL[INSTALL.index(START) : INSTALL.index(END)]
    fakes = (
        "function Get-ScheduledTask($TaskName, $ErrorAction) { $true }\n"
        'function Stop-ScheduledTask($TaskName) { Write-Output "STOP|$TaskName" }\n'
    )
    script = _write(tmp_path / "abschnitt.ps1", HEAD + fakes + section)
    running = {
        name: subprocess.Popen(  # noqa: S603 - eigene Kopie von ping.exe, feste Argumente
            [str(monitoring / name / FILES[name]), "-n", "120", "127.0.0.1"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        for name in FILES
    }
    try:
        out = _powershell(script, "-InstallDirectory", f"'{program}'")
        assert "FEHLER" not in out
        assert [line for line in out.splitlines() if line.startswith("STOP")] == [
            "STOP|nicht-vorhanden-alertmanager"
        ]
        assert running["alertmanager"].wait(timeout=10) is not None
        assert [name for name, process in running.items() if process.poll() is None] == [
            "starter",
            "prometheus",
            "blackbox_exporter",
            "grafana",
        ]
    finally:
        for process in running.values():
            if process.poll() is None:
                process.kill()
            process.wait(timeout=10)


TASK = """<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.3" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <Triggers><BootTrigger /></Triggers>
  <Principals><Principal id="Author"><UserId>S-1-5-19</UserId></Principal></Principals>
  <Actions Context="Author"><Exec><Command>C:\\s\\python.exe</Command>
  <Arguments>"C:\\s\\runlogged.py" -- "C:\\p.exe" --a=1 &amp; b</Arguments>
  <WorkingDirectory>C:\\p</WorkingDirectory></Exec></Actions>
</Task>"""


@needs_powershell
def test_a_running_task_stays_only_with_the_same_call_and_account(tmp_path: Path) -> None:
    text = INSTALL.replace("\r\n", "\n")
    function = text[text.index("function Test-TaskCurrent") : text.index("# --- 1. Laufende")]
    account = text[
        text.index("function Get-AccountSid") : text.index("$previousServiceSid = $null")
    ]
    head = (
        'Set-StrictMode -Version Latest\n$ErrorActionPreference = "Stop"\n$state = "Running"\n'
        "function Get-ScheduledTask($TaskName, $ErrorAction)"
        " { [pscustomobject]@{ State = $script:state } }\n"
        f"$xml = @'\n{TASK}\n'@\n"
        "function Export-ScheduledTask($TaskName) { $script:xml }\n"
    )
    call = '"C:\\s\\runlogged.py" -- "C:\\p.exe" --a=1 & b'
    body = (
        "function Check($e, $a, $d, $s) { Write-Output \"$(Test-TaskCurrent 'x' $e $a $d $s)\" }\n"
        f"Check 'C:\\s\\python.exe' '{call}' 'C:\\p' 'S-1-5-19'\n"
        f"Check 'C:\\anders.exe' '{call}' 'C:\\p' 'S-1-5-19'\n"
        f"Check 'C:\\s\\python.exe' '{call}2' 'C:\\p' 'S-1-5-19'\n"
        f"Check 'C:\\s\\python.exe' '{call}' 'C:\\p' 'S-1-5-18'\n"
        "$script:state = 'Ready'\n"
        f"Check 'C:\\s\\python.exe' '{call}' 'C:\\p' 'S-1-5-19'\n"
    )
    out = _powershell(_write(tmp_path / "aufgabe.ps1", head + account + function + body))
    assert out.splitlines() == ["True", "False", "False", "False", "False"]


@needs_powershell
def test_the_backup_leaves_running_programs_alone(tmp_path: Path) -> None:
    """Sichern und Zurückspielen fassen nicht an, was weiterläuft, auch nicht Grafanas Datenbank."""
    program = tmp_path / "portal"
    monitoring = _monitoring(program / "monitoring")
    (program / "VERSION").write_text("alt")
    data = tmp_path / "daten/monitoring-daten/grafana"
    data.mkdir(parents=True)
    (data / "grafana.db").write_text("db")
    body = (
        f"$s = @{{ InstallDirectory = '{program}'; SiteDirectory = '{tmp_path / 'site'}';"
        f" DataRoot = '{tmp_path / 'daten'}'; TaskName = 'x' }}\n"
        "$kept = @('prometheus', 'grafana')\n"
        "Remove-Tree $previousDir\nNew-Item -ItemType Directory -Path $previousDir | Out-Null\n"
        "foreach ($f in Get-Folders $s $kept) { if (Test-Path $f.Path)"
        " { Invoke-Mirror $f.Path (Join-Path $previousDir $f.Name) $f.Exclude } }\n"
        f"Set-Content '{program}\\VERSION' 'neu'\n"
        f"Set-Content '{monitoring}\\alertmanager\\alertmanager.exe' 'neu'\n"
        f"Set-Content '{monitoring}\\prometheus\\prometheus.exe' 'laeuft'\n"
        "foreach ($f in Get-Folders $s $kept) { $from = Join-Path $previousDir $f.Name\n"
        "  if (Test-Path $from) { Invoke-Mirror $from $f.Path $f.Exclude } }\n"
        "Write-Output (@(Get-Folders $s | ForEach-Object { $_.Name }) -join ',')\n"
        "Write-Output (@(Get-Folders $s $kept | ForEach-Object { $_.Name }) -join ',')\n"
    )
    out = _functions(tmp_path, body).splitlines()
    assert out == [
        "programm,website,website-prometheus,website-grafana,grafana",
        "programm,website,website-prometheus,website-grafana",
    ]
    saved = tmp_path / "auto-update/intern/vorher"
    assert not (saved / "grafana").exists()
    assert sorted(p.name for p in (saved / "programm/monitoring").iterdir()) == [
        "alertmanager",
        "blackbox_exporter",
        "programme.json",
    ]
    assert (program / "VERSION").read_text() == "alt"
    assert (monitoring / "alertmanager/alertmanager.exe").read_text() == "alertmanager"
    assert (monitoring / "prometheus/prometheus.exe").read_text().strip() == "laeuft"
    assert (monitoring / "starter/python.exe").is_file()
    assert (monitoring / "grafana/bin/grafana.exe").is_file()


@needs_powershell
def test_the_update_silences_only_the_alert_about_the_portal(tmp_path: Path) -> None:
    calls: list[tuple[str, str, object]] = []

    class Alertmanager(BaseHTTPRequestHandler):
        def _answer(self) -> None:
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            calls.append((self.command, self.path, json.loads(body) if body else None))
            answer = b'{"silenceID":"abc"}' if self.command == "POST" else b""
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(answer)))
            self.end_headers()
            self.wfile.write(answer)

        do_POST = do_DELETE = _answer  # noqa: N815 - Namen von http.server

        def log_message(self, *_args: object) -> None:
            return None

    server = HTTPServer(("127.0.0.1", 0), Alertmanager)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        out = _functions(
            tmp_path,
            f'$alertmanagerUrl = "http://127.0.0.1:{server.server_port}/api/v2"\n'
            "$journal = [pscustomobject]@{ to = '7.0.0'; silence = (Add-Silence 90 'für 7.0.0') }\n"
            "Write-Output $journal.silence\nComplete-Silence $journal\n"
            "Complete-Silence ([pscustomobject]@{ to = '7.0.0' })\n",
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=10)
    assert out == "abc"
    assert [(method, path) for method, path, _ in calls] == [
        ("POST", "/api/v2/silences"),
        ("POST", "/api/v2/silences"),
        ("DELETE", "/api/v2/silence/abc"),
    ]
    first = calls[0][2]
    assert isinstance(first, dict)
    assert first["matchers"] == [
        {"name": "alertname", "value": "PortalNichtAbfragbar", "isRegex": False, "isEqual": True}
    ]
    assert first["comment"] == "für 7.0.0"
    assert first["startsAt"] < first["endsAt"]
