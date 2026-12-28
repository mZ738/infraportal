"""Server / Systeme: einen Dienst starten und den Server neu starten (seit 3.51.0).

Beides läuft über WinRM mit dem Konto, das der Benutzer im Formular eingibt, nicht mit dem Konto
der Inventarisierung: Das Portal selbst hat auf den Servern nur Leserechte. Das eingegebene
Konto braucht lokale Administratorrechte auf dem Server; ob es sie hat, entscheidet der Server.
Deshalb darf jeder Benutzer der Anwendung die Formulare öffnen, auch mit der Rolle „Nur-Lesen“.

Das Passwort lebt nur in diesem Aufruf: nicht in der Datenbank, nicht im Protokoll, nicht in
einer Fehlermeldung. Fehler der Verbindung gehen durch ``integrations.winrm.client.classify``
und kommen ohne Rohmeldung zurück.
"""

from __future__ import annotations

from collections.abc import Callable

from ..integrations.net import allowed, resolve_host
from ..integrations.remote import REASON_AUTH, clean, remote_text
from ..integrations.winrm.client import classify, execute_ps
from ..integrations.winrm.powershell import ps_literal
from .config import InventorySettings

SERVICE_WAIT_SECONDS = 60
"""So lange wartet das Portal darauf, dass der Dienst läuft."""
RESTART_DELAY_SECONDS = 60
"""So lange nach der Anforderung fährt der Server herunter; angemeldete Benutzer sehen den
Hinweis von Windows mit dem Grund."""
MAX_ACCOUNT = 200
MAX_PASSWORD = 256
MAX_REASON = 200
MAX_SERVICE_NAME = 256
"""Windows erlaubt 256 Zeichen für den Namen eines Dienstes."""

Runner = Callable[[str, str, str, str, InventorySettings, int], str]
"""Führt PowerShell auf dem Server aus: Host, Konto, Passwort, Skript, WinRM, Wartezeit."""


class ControlError(Exception):
    """Fehler mit einem Text, der gezeigt werden darf (ohne Zugangsdaten)."""

    def __init__(self, message: str, *, auth: bool = False) -> None:
        super().__init__(message)
        self.auth = auth
        """Der Server hat die Anmeldung abgewiesen."""


def start_script(service: str, wait_seconds: int = SERVICE_WAIT_SECONDS) -> str:
    """PowerShell, das den Dienst startet, wartet und den Zustand ausgibt.

    Über ``ServiceController`` statt ``Start-Service``: Dessen ``-Name`` liest ``*`` und ``?``
    als Platzhalter, ein Name mit solchen Zeichen träfe mehrere Dienste.
    """
    return (
        "$ErrorActionPreference = 'Stop'\n"
        "try {\n"
        "  Add-Type -AssemblyName System.ServiceProcess\n"
        "  $s = New-Object System.ServiceProcess.ServiceController -ArgumentList"
        f" {ps_literal(service)}\n"
        "  if ($s.Status -ne 'Running') {\n"
        "    if ($s.Status -ne 'StartPending') { $s.Start() }\n"
        f"    $s.WaitForStatus('Running', [TimeSpan]::FromSeconds({int(wait_seconds)}))\n"
        "  }\n"
        "  $s.Refresh()\n"
        "  'STATE ' + $s.Status\n"
        "} catch {\n"
        "  $e = $_.Exception.GetBaseException()\n"
        "  if ($e -is [System.ServiceProcess.TimeoutException]) { 'TIMEOUT' }"
        " else { 'ERROR ' + $e.Message }\n"
        "}\n"
    )


def restart_comment(username: str, reason: str) -> str:
    """Text, den Windows beim Herunterfahren zeigt und ins Systemprotokoll schreibt (1074).

    Doppelte Anführungszeichen stören die Übergabe an ``shutdown.exe``; Windows nimmt höchstens
    512 Zeichen.
    """
    text = " ".join(f"Infrastruktur-Portal, {username}: {reason}".split())
    return text.replace('"', "'")[:500]


def restart_script(comment: str, delay_seconds: int = RESTART_DELAY_SECONDS) -> str:
    """PowerShell, das den Neustart mit Frist und Grund anfordert (geplant, ``/d p:0:0``)."""
    return (
        "$ErrorActionPreference = 'Continue'\n"
        f"$out = & shutdown.exe /r /t {int(delay_seconds)} /d p:0:0 /c {ps_literal(comment)} 2>&1\n"
        "if ($LASTEXITCODE -eq 0) { 'OK' }"
        " else { 'ERROR ' + $LASTEXITCODE + ' ' +"
        " (($out | ForEach-Object { [string]$_ }) -join ' ') }\n"
    )


def winrm_run(
    host: str,
    username: str,
    password: str,
    script: str,
    settings: InventorySettings,
    wait_seconds: int,
) -> str:
    """Führt das Skript mit dem eingegebenen Konto aus und liefert seine Ausgabe."""
    try:
        output, _streams, _had_errors = execute_ps(
            host,
            username,
            password,
            script,
            settings,
            connection_timeout=settings.timeout_seconds,
            read_timeout=wait_seconds + 60,
            operation_timeout=wait_seconds + 30,
        )
    except Exception as exc:
        # Nie die Rohmeldung: Sie kann Teile der Anmeldung enthalten.
        outcome = classify(exc)
        raise ControlError(outcome.error, auth=outcome.reason == REASON_AUTH) from None
    return output


def _last_line(output: str) -> str:
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    return lines[-1] if lines else ""


class ServerControl:
    """Dienst starten und Neustart anfordern, je Aufruf mit einem eingegebenen Konto."""

    def __init__(
        self,
        settings: InventorySettings,
        *,
        runner: Runner = winrm_run,
        resolve: Callable[[str, int], list[str]] = resolve_host,
    ) -> None:
        self._settings = settings
        self.runner = runner
        self.resolve = resolve

    def _check(self, host: str) -> None:
        """Dieselbe Vorprüfung wie die Inventarisierung: auflösbar und im erlaubten Netz."""
        try:
            addresses = self.resolve(host, self._settings.port)
        except (OSError, UnicodeError):
            addresses = []
        if not addresses:
            raise ControlError(f"„{host}“ lässt sich nicht auflösen")
        if not any(allowed(a, self._settings.extra_networks) for a in addresses):
            raise ControlError(f"Adresse nicht erlaubt ({', '.join(addresses[:3])})")

    def start_service(self, host: str, service: str, username: str, password: str) -> None:
        """Startet den Dienst und kehrt zurück, wenn er läuft; sonst ``ControlError``."""
        self._check(host)
        last = _last_line(
            self.runner(
                host,
                username,
                password,
                start_script(service),
                self._settings,
                SERVICE_WAIT_SECONDS,
            )
        )
        if last == "STATE Running":
            return
        if last == "TIMEOUT":
            raise ControlError(f"Der Dienst läuft nach {SERVICE_WAIT_SECONDS} Sekunden noch nicht.")
        if last.startswith("STATE "):
            raise ControlError(f"Der Dienst läuft nicht (Zustand {clean(last[6:])}).")
        if last.startswith("ERROR "):
            raise ControlError(f"Der Server meldet: {remote_text(last[6:])}")
        raise ControlError("Der Server hat keinen Zustand des Dienstes geliefert.")

    def restart(self, host: str, comment: str, username: str, password: str) -> None:
        """Fordert den Neustart an; der Server fährt nach ``RESTART_DELAY_SECONDS`` herunter."""
        self._check(host)
        last = _last_line(
            self.runner(host, username, password, restart_script(comment), self._settings, 30)
        )
        if last == "OK":
            return
        if last.startswith("ERROR "):
            raise ControlError(f"Der Server meldet: {remote_text(last[6:])}")
        raise ControlError("Der Server hat den Neustart nicht bestätigt.")
