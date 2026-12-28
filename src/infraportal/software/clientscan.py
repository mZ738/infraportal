"""Den SCCM-Client eines Servers neu abfragen lassen (seit 3.62.0).

Fehlt ein Patch an einem Server oder nennt der Client ihn gar nicht, hilft oft ein neuer Scan: Das
Portal stößt per WinRM im Client des Configuration Manager zwei Aktionen an, wie „Aktionen“ in
der Systemsteuerung des Clients:

- ``{…113}`` Update-Scan (der Client fragt seinen Update-Punkt neu ab),
- ``{…108}`` Bewertung der Bereitstellungen (was davon ist dem Server zugewiesen).

Der Aufruf ist ``SMS_Client.TriggerSchedule`` im Namensraum ``root\\ccm``. Das Portal installiert
dabei nichts. Der Client arbeitet danach einige Minuten; nach ``SOFTWARE_SCCM_RESCAN_MINUTES``
fragt das Portal den Server voll neu ab, damit Patch-Stand und Bereitstellungen aktuell sind.

Aufträge und die Sperre „ein Auftrag je Server“ kommen aus ``deploy.Installer``; Konto und
Passwort leben wie dort nur im Speicher des Auftrags. Ein Installationsfenster gilt hier nicht:
Der Scan ändert am Server nichts.

Nicht gemessen (Stand 3.62.0): Der Ablauf ist gegen keinen echten Client gelaufen. Ob die
Reihenfolge der beiden Aktionen reicht oder die Bewertung erst nach dem Ende des Scans neu
angestoßen werden müsste, zeigt erst ein Server mit Client.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable

from ..integrations.winrm.powershell import ps_literal
from .deploy import (
    SCHEDULE_NOW,
    STATE_FAILED,
    STATE_STARTED,
    DeployError,
    Installer,
    JobFields,
    Target,
)

logger = logging.getLogger(__name__)

KIND_SCAN = "sccm-scan"
KIND_SCAN_TITLE = "Neu-Abfrage durch den SCCM-Client"
SCAN_PRODUCT = "SCCM-Client"
SCAN_ACTION = "Update-Scan und Bewertung der Bereitstellungen"
SCAN_SCHEDULES = (
    ("{00000000-0000-0000-0000-000000000113}", "Update-Scan"),
    ("{00000000-0000-0000-0000-000000000108}", "Bewertung der Bereitstellungen"),
)
SCRIPT_TIMEOUT_SECONDS = 120
_RESULT = "RESULT "

Later = Callable[[float, Callable[[], None]], None]
"""Führt etwas nach so vielen Sekunden aus (in Tests ersetzt)."""


def scan_script() -> str:
    """PowerShell (Windows PowerShell 5.1): stößt beide Aktionen an, in der Reihenfolge Scan,
    Bewertung.

    Letzte Zeile: ``RESULT triggered`` oder ``RESULT refused <Nummer der Aktion> <Typ des
    Fehlers>``. Nie die Meldung des Fehlers: Sie kann Namen vom Server tragen.
    """
    lines = ["$ErrorActionPreference = 'Stop'"]
    for number, (schedule, _title) in enumerate(SCAN_SCHEDULES, 1):
        lines.append(
            "try { $null = Invoke-WmiMethod -Namespace 'root\\ccm' -Class SMS_Client"
            f" -Name TriggerSchedule -ArgumentList {ps_literal(schedule)} }}"
            f" catch {{ 'RESULT refused {number} ' + $_.Exception.GetType().Name; return }}"
        )
    lines.append("'RESULT triggered'")
    return "\n".join(lines) + "\n"


def parse_scan(lines: list[str]) -> tuple[bool, str]:
    """(angestoßen, Text zum Ergebnis) aus der letzten Zeile des Skripts."""
    last = lines[-1].strip() if lines else ""
    if last == f"{_RESULT}triggered":
        return True, f"{SCAN_ACTION} angestoßen."
    parts = last.split()
    if len(parts) >= 3 and last.startswith(f"{_RESULT}refused ") and parts[2].isdigit():
        index = int(parts[2])
        if 1 <= index <= len(SCAN_SCHEDULES):
            kind = parts[3][:60] if len(parts) > 3 and parts[3].isalnum() else "unbekannt"
            title = SCAN_SCHEDULES[index - 1][1]
            return False, (
                f"Der Client hat „{title}“ nicht angenommen ({kind}). Läuft auf dem Server der"
                " Client des Configuration Manager, und hat das Konto lokale"
                " Administratorrechte?"
            )
    return False, "Der Server hat kein Ergebnis gemeldet."


def _timer(seconds: float, action: Callable[[], None]) -> None:
    timer = threading.Timer(seconds, action)
    timer.daemon = True
    timer.name = "software-sccm-rescan"
    timer.start()


class ClientScan:
    """Stößt Scan und Bewertung auf mehreren Servern an und fragt sie später neu ab."""

    def __init__(self, installer: Installer, wait_minutes: int, *, requery: bool) -> None:
        self._installer = installer
        self.wait_minutes = wait_minutes
        self.requery = requery
        """Fragt das Portal selbst ab (Inventarisierung an)? Sonst bleibt es beim Anstoßen."""
        self.later: Later = _timer

    def start(
        self,
        systems: list[tuple[int, str]],
        *,
        article: str,
        actor: str,
        ip: str,
        account: str,
        password: str,
        on_queued: Callable[[], None] | None = None,
    ) -> tuple[list[int], list[str]]:
        """Wie ``Installer.start_jobs``: Nummern der Aufträge, oder die Namen der belegten
        Server. ``article`` ist nur der Anlass (KB-Nummer aus der Patch-Suche) und steht im
        Auftrag; gescannt wird immer alles."""
        fields = JobFields(None, SCAN_PRODUCT, SCAN_ACTION, article[:40], KIND_SCAN, "")

        def run_one(job_id: int, system_id: int, system: str, secret: str) -> bool:
            return self._run_one(job_id, system_id, system, actor, ip, account, secret)

        return self._installer.start_jobs(
            fields,
            systems,
            run_one,
            actor=actor,
            account=account,
            password=password,
            on_queued=on_queued,
            schedule=SCHEDULE_NOW,
        )

    def _requery_later(self, job_id: int, system_id: int) -> None:
        requery = self._installer.requery
        if requery is None:
            return

        def action() -> None:
            try:
                requery(system_id)
            except Exception as exc:  # nie die Rohmeldung
                logger.warning("Neuabfrage nach Scan-Auftrag %d: %s", job_id, type(exc).__name__)

        self.later(self.wait_minutes * 60, action)

    def _run_one(
        self,
        job_id: int,
        system_id: int,
        system: str,
        actor: str,
        ip: str,
        account: str,
        password: str,
    ) -> bool:
        """Führt einen Auftrag aus; True, wenn der Server die Anmeldung abgewiesen hat."""
        installer = self._installer
        if not installer.jobs.begin(job_id):
            return False
        triggered, message, rejected = False, "", False
        target: Target | None = None
        try:
            target = installer.target_factory(system, account, password)
            triggered, message = parse_scan(target.script(scan_script(), SCRIPT_TIMEOUT_SECONDS))
        except DeployError as exc:
            message = str(exc)
            rejected = exc.auth
        except Exception as exc:  # nie die Rohmeldung: sie kann Zugangsdaten wiederholen
            logger.error("Scan-Auftrag %d: unerwarteter Fehler (%s)", job_id, type(exc).__name__)
            message = f"Unerwarteter Fehler ({type(exc).__name__})"
        finally:
            if target is not None:
                target.close()
        if triggered:
            if self.requery and installer.requery is not None:
                self._requery_later(job_id, system_id)
                message += (
                    f" Das Portal fragt den Server in {self.wait_minutes} Minuten neu ab;"
                    " erst danach zeigt die Patch-Suche den neuen Stand. Ein Neustart des"
                    " Portals bis dahin verwirft diese Abfrage."
                )
            else:
                message += (
                    " Das Portal fragt Server nicht selbst ab: Den neuen Stand zeigt die"
                    " Patch-Suche nach der nächsten Meldung des Servers."
                )
        state = STATE_STARTED if triggered else STATE_FAILED
        installer.jobs.finish(job_id, state, message, None, "")
        summary = f"{system}: {'angestoßen' if triggered else 'fehlgeschlagen'}, {message}"
        logger.info("Scan-Auftrag %d von %s: %s", job_id, actor, summary)
        installer.record(
            actor, ip, "SCCM-Neuabfrage beendet", summary, "ok" if triggered else "fehlgeschlagen"
        )
        return rejected
