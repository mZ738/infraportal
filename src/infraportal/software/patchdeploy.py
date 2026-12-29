"""Installation eines bereitgestellten Updates über den SCCM-Client (seit 3.59.0).

Das Portal bringt keine Datei auf den Server: Es ruft per WinRM im Client des Configuration
Manager ``CCM_SoftwareUpdatesManager.InstallUpdates`` auf, wie „Installieren“ im Softwarecenter.
Das geht nur für Updates, die dem Server bereitgestellt sind (Klasse ``CCM_SoftwareUpdate``);
woher und was installiert wird, bestimmt weiter der Configuration Manager.

Aufträge, Warten auf das Fenster, Abbrechen und die Sperre „ein Auftrag je Server“ kommen aus
``deploy.Installer``. Konto und Passwort leben wie dort nur im Speicher des Auftrags.

Neustart: je Start wählbar, nur Admins. Das Portal
startet den Server nur neu, wenn der Client nach der Installation einen Neustart verlangt und
das Fenster des Servers in dem Moment offen ist.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from ..db import utc_now
from ..integrations.winrm.powershell import ps_literal
from ..systems.updates import STATE_TITLES as CLIENT_STATES
from .deploy import (
    SCHEDULE_NOW,
    STATE_FAILED,
    STATE_OK,
    STATE_REBOOT,
    STATE_SKIPPED,
    STATE_STARTED,
    STATE_TITLES,
    DeployError,
    Installer,
    JobFields,
    Target,
)

logger = logging.getLogger(__name__)

KIND_UPDATE = "sccm-update"
KIND_TITLE = "Update über den SCCM-Client"
RESTART_ARGUMENT = "Neustart, wenn nötig"
"""Steht im Auftrag als Parameter, wenn der Neustart gewählt wurde."""
RESTART_DELAY_SECONDS = 60
POLL_SECONDS = 15
ERROR_GRACE_SECONDS = 60
"""So lange gilt ein Fehler nicht als Ergebnis: Ein früher gescheitertes Update steht bis zum
neuen Versuch des Clients noch auf „Fehler“ (Annahme, an keinem Server gemessen)."""
WAIT_POLLS = 4
"""Nach so vielen Abfragen in Folge, in denen der Client nur wartet (Wartungsfenster des Clients,
Anmeldung), endet der Auftrag als „angestoßen“ und der nächste Server kommt an die Reihe."""

_ARTICLE = re.compile(r"^[0-9A-Za-z-]{1,20}$")
_RESULT = "RESULT "


def valid_article(article: str) -> bool:
    """Nummer des Artikels, wie sie ins Skript darf (ohne „KB“)."""
    return bool(_ARTICLE.match(article))


def kb(article: str) -> str:
    return f"KB{article}" if article.isdigit() else article


def install_script(article: str, timeout_seconds: int, poll_seconds: int = POLL_SECONDS) -> str:
    """PowerShell (Windows PowerShell 5.1): stößt die Installation aller offenen Updates des
    Artikels an und beobachtet sie bis zu einem Ergebnis oder zur Zeitgrenze.

    Letzte Zeile der Ausgabe: ``RESULT <wort> [wert]`` (siehe ``parse_result``). Nach der
    Zeitgrenze bricht das Skript nichts ab; der Client arbeitet weiter.
    """
    if not valid_article(article):
        raise ValueError("Artikel ungültig")
    return (
        "$ErrorActionPreference = 'Stop'\n"
        f"$article = {ps_literal(article)}\n"
        "$ns = 'root\\ccm\\ClientSDK'\n"
        "$reboot = 8, 9, 10\n"
        "$waiting = 14, 15, 16, 17, 18, 19, 22, 23\n"
        "function Get-Open { @(Get-WmiObject -Namespace $ns -Class CCM_SoftwareUpdate |"
        " Where-Object { [string]$_.ArticleID -eq $article }) }\n"
        "$todo = Get-Open\n"
        "if ($todo.Count -eq 0) { 'RESULT none'; return }\n"
        "$start = @($todo | Where-Object { $reboot -notcontains [int]$_.EvaluationState })\n"
        "if ($start.Count -eq 0) { 'RESULT reboot'; return }\n"
        "$manager = [wmiclass]($ns + ':CCM_SoftwareUpdatesManager')\n"
        "$answer = $manager.InstallUpdates([System.Management.ManagementObject[]]$start)\n"
        "if ([int]$answer.ReturnValue -ne 0) { 'RESULT refused ' + [int]$answer.ReturnValue;"
        " return }\n"
        "$begin = Get-Date\n"
        f"$end = $begin.AddSeconds({int(timeout_seconds)})\n"
        "$last = ''\n"
        "$idle = 0\n"
        "while ((Get-Date) -lt $end) {\n"
        f"    Start-Sleep -Seconds {int(poll_seconds)}\n"
        "    $now = Get-Open\n"
        "    $open = @($now | Where-Object { [int]$_.EvaluationState -ne 12 })\n"
        "    if ($open.Count -eq 0) { 'RESULT done'; return }\n"
        "    $states = @($open | ForEach-Object { [int]$_.EvaluationState })\n"
        "    $last = ($states -join ',')\n"
        "    $failed = @($open | Where-Object { [int]$_.EvaluationState -eq 13 })\n"
        "    if ($failed.Count -gt 0 -and ((Get-Date) - $begin).TotalSeconds -ge"
        f" {ERROR_GRACE_SECONDS}) {{ 'RESULT error ' + [string]$failed[0].ErrorCode; return }}\n"
        "    if (@($states | Where-Object { $reboot -notcontains $_ }).Count -eq 0)"
        " { 'RESULT reboot'; return }\n"
        "    if (@($states | Where-Object { $waiting -notcontains $_ -and"
        " $reboot -notcontains $_ }).Count -eq 0) { $idle++ } else { $idle = 0 }\n"
        f"    if ($idle -ge {WAIT_POLLS}) {{ 'RESULT waiting ' + $last; return }}\n"
        "}\n"
        "'RESULT running ' + $last\n"
    )


def restart_script(delay_seconds: int = RESTART_DELAY_SECONDS) -> str:
    """Geplanter Neustart über Windows selbst; die Frist lässt der Antwort über WinRM Zeit."""
    return (
        "$ErrorActionPreference = 'Stop'\n"
        f"$null = & shutdown.exe /r /t {int(delay_seconds)} /d p:2:17"
        " /c 'Portal: Neustart nach der Installation eines Updates' 2>&1\n"
        "'RESULT restart ' + $LASTEXITCODE\n"
    )


@dataclass(frozen=True)
class Outcome:
    state: str
    message: str
    code: int | None = None


def _states_text(raw: str) -> str:
    """Zustände des Clients (``7,14``) als Text."""
    titles: list[str] = []
    for part in raw.split(","):
        if part.strip().isdigit():
            number = int(part)
            title = CLIENT_STATES.get(number, f"Zustand {number}")
            if title not in titles:
                titles.append(title)
    return ", ".join(titles) or "unbekannt"


def _error_label(raw: str) -> str:
    """Fehlercode des Clients wie in seinem Protokoll (0x80240022)."""
    text = raw.strip()
    if text.lstrip("-").isdigit():
        return f"0x{int(text) & 0xFFFFFFFF:08X}"
    return "ohne Code"


def parse_result(lines: list[str], timeout_minutes: int) -> Outcome:
    """Ergebnis aus der letzten Zeile des Skripts; ohne lesbare Zeile ein ``DeployError``."""
    last = lines[-1] if lines else ""
    if not last.startswith(_RESULT):
        raise DeployError("Der Server hat kein Ergebnis geliefert (keine Rückmeldung des Skripts).")
    word, _, value = last[len(_RESULT) :].strip().partition(" ")
    value = value.strip()[:60]
    if word == "none":
        return Outcome(
            STATE_SKIPPED,
            "Der Client nennt das Update nicht mehr als offen: inzwischen installiert oder nicht"
            " mehr bereitgestellt.",
        )
    if word == "refused":
        code = int(value) if value.lstrip("-").isdigit() else None
        return Outcome(
            STATE_FAILED, f"Der Client hat den Auftrag abgelehnt (Rückgabewert {value}).", code
        )
    if word == "done":
        return Outcome(STATE_OK, "Der Client nennt das Update nicht mehr als offen.")
    if word == "reboot":
        return Outcome(STATE_REBOOT, "Installiert; der Client verlangt einen Neustart.")
    if word == "error":
        return Outcome(STATE_FAILED, f"Der Client meldet einen Fehler ({_error_label(value)}).")
    if word == "waiting":
        return Outcome(
            STATE_STARTED, f"Angestoßen; der Client wartet selbst: {_states_text(value)}."
        )
    if word == "running":
        return Outcome(
            STATE_STARTED,
            f"Zeitgrenze von {timeout_minutes} Minuten erreicht; der Client arbeitet weiter."
            f" Zuletzt: {_states_text(value)}.",
        )
    raise DeployError("Der Server hat ein unbekanntes Ergebnis geliefert.")


WindowOpen = Callable[[int, datetime], bool]
"""Ist das Fenster des Servers (Nummer) zum Zeitpunkt offen?"""


class PatchInstaller:
    """Startet die Installation eines Updates auf mehreren Servern über deren SCCM-Client."""

    def __init__(self, installer: Installer) -> None:
        self._installer = installer
        self.clock: Callable[[], datetime] = utc_now

    def start(
        self,
        article: str,
        title: str,
        systems: list[tuple[int, str]],
        *,
        restart: bool,
        window_open: WindowOpen,
        actor: str,
        ip: str,
        account: str,
        password: str,
        on_queued: Callable[[], None] | None = None,
        schedule: str = SCHEDULE_NOW,
        not_before: list[datetime | None] | None = None,
        recheck: Callable[[int, datetime], datetime | None] | None = None,
    ) -> tuple[list[int], list[str]]:
        """Wie ``Installer.start``: Nummern der Aufträge, oder die Namen der belegten Server."""
        if not valid_article(article):
            raise ValueError("Artikel ungültig")
        fields = JobFields(
            None,
            kb(article),
            " ".join(title.split())[:300],
            "",
            KIND_UPDATE,
            RESTART_ARGUMENT if restart else "",
        )

        def run_one(job_id: int, system_id: int, system: str, secret: str) -> bool:
            return self._run_one(
                job_id, article, system_id, system, actor, ip, account, secret, restart, window_open
            )

        return self._installer.start_jobs(
            fields,
            systems,
            run_one,
            actor=actor,
            account=account,
            password=password,
            on_queued=on_queued,
            schedule=schedule,
            not_before=not_before,
            recheck=recheck,
            quiet=True,
        )

    def _restart(self, target: Target, system_id: int, window_open: WindowOpen) -> tuple[str, bool]:
        """Text zum Ergebnis und ob der Neustart ausgelöst ist."""
        if not window_open(system_id, self.clock()):
            return (
                " Kein Neustart durch das Portal: Das Fenster des Servers ist geschlossen.",
                False,
            )
        try:
            lines = target.script(restart_script(), 60)
        except DeployError:
            return " Der Neustart ließ sich nicht auslösen.", False
        if lines and lines[-1] == f"{_RESULT}restart 0":
            return f" Neustart in {RESTART_DELAY_SECONDS} Sekunden ausgelöst.", True
        return " Der Neustart ließ sich nicht auslösen.", False

    def _run_one(
        self,
        job_id: int,
        article: str,
        system_id: int,
        system: str,
        actor: str,
        ip: str,
        account: str,
        password: str,
        restart: bool,
        window_open: WindowOpen,
    ) -> bool:
        """Führt einen Auftrag aus; True, wenn der Server die Anmeldung abgewiesen hat."""
        installer = self._installer
        if not installer.jobs.begin(job_id):
            return False
        minutes = installer.install_timeout_minutes
        outcome = Outcome(STATE_FAILED, "")
        rejected = restarted = False
        target: Target | None = None
        try:
            target = installer.target_factory(system, account, password)
            lines = target.script(install_script(article, minutes * 60), minutes * 60)
            outcome = parse_result(lines, minutes)
            if restart and outcome.state == STATE_REBOOT:
                text, restarted = self._restart(target, system_id, window_open)
                outcome = Outcome(outcome.state, outcome.message + text, outcome.code)
        except DeployError as exc:
            outcome = Outcome(STATE_FAILED, str(exc))
            rejected = exc.auth
        except Exception as exc:  # nie die Rohmeldung: sie kann Zugangsdaten wiederholen
            logger.error("Update-Auftrag %d: unerwarteter Fehler (%s)", job_id, type(exc).__name__)
            outcome = Outcome(STATE_FAILED, f"Unerwarteter Fehler ({type(exc).__name__})")
        finally:
            if target is not None:
                target.close()
        # Nach einem ausgelösten Neustart nicht abfragen: Der Server fährt gerade herunter.
        if outcome.state in (STATE_OK, STATE_REBOOT) and not restarted and installer.requery:
            try:
                installer.requery(system_id)
            except Exception as exc:
                logger.warning("Neuabfrage nach Update-Auftrag %d: %s", job_id, type(exc).__name__)
        if restarted and installer.maintenance is not None:
            installer.maintenance.restarting(job_id)
        installer.jobs.finish(job_id, outcome.state, outcome.message, outcome.code, "")
        failed = outcome.state == STATE_FAILED
        summary = f"{kb(article)} auf {system}: {STATE_TITLES[outcome.state]}, {outcome.message}"
        logger.info("Update-Auftrag %d von %s: %s", job_id, actor, summary)
        installer.record(
            actor, ip, "Patch-Installation beendet", summary, "fehlgeschlagen" if failed else "ok"
        )
        return rejected
