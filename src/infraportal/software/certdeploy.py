"""Ein Zertifikat auf Server bringen und IIS-Bindungen darauf umstellen (seit 3.62.0).

Einstieg ist das Zertifikatsinventar: Beim Hochladen oder Ersetzen fragt es, ob das Zertifikat
gleich ausgerollt werden soll, und hält die PKCS#12-Datei dafür kurz im Arbeitsspeicher
(``keyhold``). Der Auftrag hier

1. kopiert die Datei und ihr Passwort (als zweite Datei) über ``C$`` nach ``C:\\Windows\\Temp``,
2. importiert per WinRM in den Speicher ``Cert:\\LocalMachine\\My`` und prüft den Fingerabdruck,
3. stellt die gewählten IIS-Bindungen vom alten auf den neuen Fingerabdruck um,
4. startet auf Wunsch (seit 4.2.0) jede Site neu, an der er etwas umgestellt hat,
5. entfernt auf Wunsch das alte Zertifikat samt Schlüssel, wenn keine Bindung es mehr nutzt,
6. löscht beide Dateien wieder (im Skript und noch einmal über die Freigabe).

Ohne den Wunsch startet keine Site neu: Die Bindung wechselt im laufenden Betrieb.

Das Passwort der Datei steht bewusst nicht im Skript: Die Protokollierung von Skriptblöcken auf
dem Server (Ereignis 4104) schriebe es sonst mit. Im Skript stehen nur die beiden Pfade.

Aufträge und die Sperre „ein Auftrag je Server“ kommen aus ``deploy.Installer``; Konto, Passwort
und Datei leben nur im Speicher des Auftrags. Ein Installationsfenster gilt hier nicht, der
Start erfolgt sofort.

Gemessen (3.62.0, Windows Server 2025): Das Skript lief als SYSTEM an einer Site mit zwei
Bindungen (ohne und mit SNI); Import, Umstellen, ``OLD removed``/``OLD kept`` und ``BINDING n
other`` verhielten sich wie beschrieben (docs/software.md). Nicht gemessen: der Weg über WinRM
und ``C$``, ältere Windows-Versionen, der Zweig ohne ``RebindSslCertificate`` (dann
``RemoveSslCertificate`` und ``AddSslCertificate``), der Neustart der Sites (4.2.0) und
Bindungen mit zentralem Zertifikatsspeicher: Sie tragen keinen Fingerabdruck und stehen nicht
zur Wahl.
"""

from __future__ import annotations

import hashlib
import io
import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field

from ..integrations.winrm.powershell import ps_literal
from .deploy import (
    SCHEDULE_NOW,
    STATE_FAILED,
    STATE_OK,
    DeployError,
    Installer,
    JobFields,
    Target,
)

logger = logging.getLogger(__name__)

KIND_CERT = "iis-cert"
KIND_CERT_TITLE = "Zertifikat für IIS (Import und Bindung)"
CERT_PRODUCT = "IIS-Zertifikat"
STORE = "My"
MAX_BINDINGS = 50
"""So viele Bindungen je Server und Auftrag."""
SCRIPT_TIMEOUT_SECONDS = 300
RESTART_TIMEOUT_SECONDS = 40
"""Zuschlag je Site mit Neustart: bis zu dreimal 10 Sekunden Warten auf den Zustand der Site und
2 Sekunden vor dem zweiten Start."""
OPTION_REMOVE_OLD = "altes Zertifikat entfernen"
OPTION_RESTART = "Sites neu starten"
"""So stehen die Zusätze in ``arguments`` des Auftrags; die Seite des Auftrags sucht danach."""
_RESULT = "RESULT "
_HEX = frozenset("0123456789ABCDEF")

IMPORT_REASONS = {
    "ThumbprintMismatch": "Der Server hat ein anderes Zertifikat importiert als erwartet.",
    "NoPrivateKey": "Das importierte Zertifikat hat auf dem Server keinen privaten Schlüssel.",
}
BINDING_REASONS = {
    "missing": "nicht mehr vorhanden",
    "other": "trägt inzwischen ein anderes Zertifikat",
}


def is_thumbprint(value: str) -> bool:
    """SHA-1 wie IIS ihn bindet: 40 Hex-Zeichen in Großbuchstaben."""
    return len(value) == 40 and all(char in _HEX for char in value)


@dataclass(frozen=True)
class Binding:
    """Eine Bindung einer IIS-Site, wie der Server sie gemeldet hat."""

    site: str
    binding: str
    """``Adresse:Port:Hostname`` wie in IIS, etwa ``*:443:app.example.org``."""


@dataclass(frozen=True)
class Rollout:
    """Was ausgerollt wird; die Datei und ihr Passwort stehen in keiner Ausgabe."""

    pfx: bytes = field(repr=False)
    pfx_password: str = field(repr=False)
    thumbprint: str
    old_thumbprint: str
    label: str
    """Name des Zertifikats für Auftrag und Protokoll (Common Name)."""
    remove_old: bool = False
    restart_sites: bool = False
    """Seit 4.2.0: Sites, an denen etwas umgestellt wurde, danach einmal neu starten."""

    @property
    def options(self) -> list[str]:
        """Die gewählten Zusätze in Worten, für Auftrag und Änderungsprotokoll."""
        chosen = [OPTION_REMOVE_OLD] if self.remove_old else []
        return chosen + ([OPTION_RESTART] if self.restart_sites else [])


def sites_of(bindings: list[Binding]) -> list[str]:
    """Die Sites der Bindungen, jede einmal; ihre Stelle ist die Nummer in ``SITE <Nummer>``."""
    return list(dict.fromkeys(binding.site for binding in bindings))


# Zustand lesen und abwarten, für den Neustart der Sites. Gefiltert wird mit Where-Object statt
# mit -Name, damit sicher nur die eine Site gemeint ist; jeder Lesefehler ergibt ''.
_RESTART_HEAD = [
    "$switched = @()",
    "function Get-PortalSiteState($name) {",
    "  try {",
    "    $found = @(Get-Website | Where-Object { $_.Name -eq $name })",
    "    if ($found.Count -eq 1) { return [string]$found[0].State }",
    "  } catch {}",
    "  return ''",
    "}",
    "function Wait-PortalSiteState($name, $state) {",
    "  $until = (Get-Date).AddSeconds(10)",
    "  do {",
    "    if ((Get-PortalSiteState $name) -eq $state) { return $true }",
    "    Start-Sleep -Milliseconds 250",
    "  } while ((Get-Date) -lt $until)",
    "  return $false",
    "}",
]
# Scheitert das Stoppen und läuft die Site noch, bleibt es dabei. Sonst zwei Startversuche.
_RESTART_LOOP = [
    "$m = 0",
    "foreach ($s in $sites) {",
    "  $m++",
    '  if ($switched -notcontains $s) { "SITE $m unchanged"; continue }',
    "  $state = Get-PortalSiteState $s",
    "  if ($state -eq '') { \"SITE $m unknown\"; continue }",
    "  if ($state -ne 'Started') { \"SITE $m stopped\"; continue }",
    "  $kind = 'Timeout'",
    "  $down = $false",
    "  try { $null = Stop-Website -Name $s; $down = Wait-PortalSiteState $s 'Stopped' }",
    "  catch { $kind = $_.Exception.GetType().Name }",
    "  if (-not $down -and (Get-PortalSiteState $s) -eq 'Started')"
    ' { "SITE $m running $kind"; continue }',
    "  $up = $false",
    "  for ($try = 1; $try -le 2 -and -not $up; $try++) {",
    "    if ($try -gt 1) { Start-Sleep -Seconds 2 }",
    "    $kind = 'Timeout'",
    "    try { $null = Start-Website -Name $s; $up = Wait-PortalSiteState $s 'Started' }",
    "    catch { $kind = $_.Exception.GetType().Name }",
    "  }",
    '  if ($up) { "SITE $m restarted" } else { "SITE $m failed $kind" }',
    "}",
]


def rollout_script(
    pfx_path: str,
    password_path: str,
    thumbprint: str,
    old_thumbprint: str,
    bindings: list[Binding],
    *,
    remove_old: bool,
    restart_sites: bool = False,
) -> str:
    """PowerShell (Windows PowerShell 5.1) für Import, Umstellen, Neustart und Aufräumen.

    Ausgabe: je Bindung ``BINDING <Nummer> ok|missing|other|error <Typ>``, mit ``restart_sites``
    je Site (``sites_of``) ``SITE <Nummer> restarted|stopped|unchanged|unknown`` oder
    ``SITE <Nummer> running|failed <Typ>`` (Neustart gescheitert, die Site läuft noch oder steht),
    mit ``remove_old`` eine Zeile ``OLD removed|kept|absent|error <Typ>``, zuletzt
    ``RESULT done`` oder ``RESULT import <Grund>``. Nie die Meldung eines Fehlers:
    Sie kann Pfade und Namen tragen.
    """
    if not is_thumbprint(thumbprint) or not is_thumbprint(old_thumbprint):
        raise ValueError("Fingerabdruck erwartet: 40 Hex-Zeichen")
    wanted = ", ".join(
        f"@{{ Site = {ps_literal(b.site)}; Binding = {ps_literal(b.binding)} }}" for b in bindings
    )
    sites = ", ".join(ps_literal(site) for site in sites_of(bindings))
    lines = [
        "$ErrorActionPreference = 'Stop'",
        f"$pfx = {ps_literal(pfx_path)}",
        f"$pwf = {ps_literal(password_path)}",
        f"$new = {ps_literal(thumbprint)}",
        f"$old = {ps_literal(old_thumbprint)}",
        f"$store = {ps_literal(STORE)}",
        f"$wanted = @({wanted})",
        *([f"$sites = @({sites})", *_RESTART_HEAD] if restart_sites else []),
        "try {",
        "  $text = [IO.File]::ReadAllText($pwf, [Text.Encoding]::UTF8)",
        "  if ($text.Length -gt 0) { $secret = ConvertTo-SecureString -String $text -AsPlainText"
        " -Force } else { $secret = New-Object System.Security.SecureString }",
        "  $text = $null",
        "  $null = Import-PfxCertificate -FilePath $pfx -CertStoreLocation"
        " ('Cert:\\LocalMachine\\' + $store) -Password $secret",
        "} catch { 'RESULT import ' + $_.Exception.GetType().Name; return }",
        "finally { Remove-Item -LiteralPath $pfx, $pwf -Force -ErrorAction SilentlyContinue }",
        "$cert = Get-Item -LiteralPath ('Cert:\\LocalMachine\\' + $store + '\\' + $new)"
        " -ErrorAction SilentlyContinue",
        "if (-not $cert) { 'RESULT import ThumbprintMismatch'; return }",
        "if (-not $cert.HasPrivateKey) { 'RESULT import NoPrivateKey'; return }",
        "try { Import-Module WebAdministration } catch"
        " { 'RESULT import ' + $_.Exception.GetType().Name; return }",
        "$failed = 0",
        "$n = 0",
        "foreach ($w in $wanted) {",
        "  $n++",
        "  try {",
        "    $b = @(Get-WebBinding -Name $w.Site -Protocol 'https' |"
        " Where-Object { $_.bindingInformation -eq $w.Binding })",
        '    if ($b.Count -ne 1) { $failed++; "BINDING $n missing"; continue }',
        "    $b = $b[0]",
        "    $current = ([string]$b.certificateHash).ToUpperInvariant()",
        '    if ($current -eq $new) { "BINDING $n ok"; continue }',
        '    if ($current -ne $old) { $failed++; "BINDING $n other"; continue }',
        "    if ($b | Get-Member -Name RebindSslCertificate)"
        " { $b.RebindSslCertificate($new, $store) }",
        "    else {",
        "      $b.RemoveSslCertificate()",
        "      try { $b.AddSslCertificate($new, $store) }",
        "      catch { try { $b.AddSslCertificate($old, $store) } catch {}; throw }",
        "    }",
        *(["    $switched += $w.Site"] if restart_sites else []),
        '    "BINDING $n ok"',
        '  } catch { $failed++; "BINDING $n error " + $_.Exception.GetType().Name }',
        "}",
    ]
    if restart_sites:
        lines += _RESTART_LOOP
    if remove_old:
        lines += [
            "if ($failed -eq 0 -and $old -ne $new) {",
            "  try {",
            "    $path = 'Cert:\\LocalMachine\\' + $store + '\\' + $old",
            "    $used = @(Get-WebBinding -Protocol 'https' | Where-Object"
            " { ([string]$_.certificateHash).ToUpperInvariant() -eq $old })",
            "    if ($used.Count -gt 0) { 'OLD kept' }",
            "    elseif (-not (Test-Path -LiteralPath $path)) { 'OLD absent' }",
            "    else { Remove-Item -LiteralPath $path -DeleteKey; 'OLD removed' }",
            "  } catch { 'OLD error ' + $_.Exception.GetType().Name }",
            "} else { 'OLD kept' }",
        ]
    lines.append("'RESULT done'")
    return "\n".join(lines) + "\n"


def _kind(parts: list[str], index: int) -> str:
    return parts[index][:60] if len(parts) > index and parts[index].isalnum() else "unbekannt"


def _names(sites: list[str]) -> str:
    return ", ".join(f"„{site}“" for site in sites[:5]) + (" …" if len(sites) > 5 else "")


def _restart_result(states: dict[int, list[str]], sites: list[str]) -> tuple[bool, str]:
    """(kein Neustart gescheitert, Text) aus den Zeilen ``SITE``; jede Site braucht eine."""
    found: dict[str, list[str]] = {}
    failures: list[str] = []
    for number, site in enumerate(sites, 1):
        state = states.get(number, ["none"])
        if state[0] in ("restarted", "stopped", "unchanged", "unknown"):
            found.setdefault(state[0], []).append(site)
        elif state[0] == "failed":
            failures.append(
                f"Die Site „{site}“ ist gestoppt, der Start ist zweimal gescheitert"
                f" ({_kind(state, 1)}). Bitte auf dem Server starten."
            )
        elif state[0] == "running":
            failures.append(
                f"Die Site „{site}“ ließ sich nicht stoppen ({_kind(state, 1)}) und läuft weiter."
            )
        else:
            found.setdefault("none", []).append(site)
    text = ""
    for key, intro in (
        ("restarted", "Neu gestartet"),
        ("stopped", "Schon vorher nicht gestartet und so belassen"),
        ("unchanged", "Nicht neu gestartet, weil dort nichts umgestellt wurde"),
        ("unknown", "Nicht neu gestartet, weil der Zustand der Site nicht lesbar war"),
        ("none", "Ohne Ergebnis zum Neustart, bitte auf dem Server prüfen"),
    ):
        if key in found:
            text += f" {intro}: {_names(found[key])}."
    if failures:
        text += " Neustart gescheitert: " + " ".join(failures[:5])
        text += " …" if len(failures) > 5 else ""
    ok = not failures and "unknown" not in found and "none" not in found
    if not ok:
        text += " Die oben gezählten Bindungen sind trotzdem umgestellt."
    return ok, text


def parse_rollout(
    lines: list[str], bindings: list[Binding], *, restart_sites: bool = False
) -> tuple[bool, str]:
    """(alles umgestellt und neu gestartet, Text zum Ergebnis) aus der Ausgabe des Skripts."""
    last = lines[-1].strip() if lines else ""
    if last.startswith(f"{_RESULT}import"):
        kind = _kind(last.split(), 2)
        reason = IMPORT_REASONS.get(
            kind,
            f"Der Import ist gescheitert ({kind}). Stimmt das Passwort der Datei, hat das Konto"
            " lokale Administratorrechte, und läuft auf dem Server ein IIS?",
        )
        return False, f"{reason} Keine Bindung wurde geändert."
    if last != f"{_RESULT}done":
        return False, "Der Server hat kein Ergebnis gemeldet. Der Stand der Bindungen ist offen."
    states: dict[int, list[str]] = {}
    restarts: dict[int, list[str]] = {}
    old = ""
    for line in lines:
        parts = line.split()
        if len(parts) >= 3 and parts[0] == "BINDING" and parts[1].isdigit():
            states[int(parts[1])] = parts[2:]
        elif len(parts) >= 3 and parts[0] == "SITE" and parts[1].isdigit():
            restarts[int(parts[1])] = parts[2:]
        elif len(parts) >= 2 and parts[0] == "OLD":
            old = parts[1] if parts[1] in ("removed", "kept", "absent") else "error"
    done = 0
    problems: list[str] = []
    for number, binding in enumerate(bindings, 1):
        state = states.get(number, ["none"])
        if state[0] == "ok":
            done += 1
            continue
        if state[0] == "error":
            text = f"Fehler ({_kind(state, 1)})"
        else:
            text = BINDING_REASONS.get(state[0], "ohne Ergebnis")
        problems.append(f"{binding.site} {binding.binding}: {text}")
    message = f"Importiert; {done} von {len(bindings)} Bindungen umgestellt."
    if problems:
        message += " Nicht umgestellt: " + "; ".join(problems[:5])
        message += " …" if len(problems) > 5 else "."
    restarted = True
    if restart_sites:
        restarted, text = _restart_result(restarts, sites_of(bindings))
        message += text
    message += {
        "removed": " Das alte Zertifikat ist entfernt.",
        "kept": " Das alte Zertifikat bleibt: Es ist noch gebunden oder nicht alles ist"
        " umgestellt.",
        "absent": " Das alte Zertifikat lag nicht mehr im Speicher.",
        "error": " Das alte Zertifikat ließ sich nicht entfernen.",
    }.get(old, "")
    return not problems and restarted, message


class CertificateRollout:
    """Importiert ein Zertifikat auf mehreren Servern und stellt deren Bindungen um."""

    def __init__(self, installer: Installer) -> None:
        self._installer = installer

    def start(
        self,
        systems: list[tuple[int, str]],
        bindings: dict[int, list[Binding]],
        rollout: Rollout,
        *,
        actor: str,
        ip: str,
        account: str,
        password: str,
        on_queued: Callable[[], None] | None = None,
    ) -> tuple[list[int], list[str]]:
        """Wie ``Installer.start_jobs``: Nummern der Aufträge, oder die Namen der belegten
        Server (dann startet nichts)."""
        fields = JobFields(
            None,
            CERT_PRODUCT,
            rollout.label[:200],
            rollout.thumbprint[:8],
            KIND_CERT,
            ", ".join(rollout.options),
        )

        def run_one(job_id: int, system_id: int, system: str, secret: str) -> bool:
            return self._run_one(
                job_id,
                system_id,
                system,
                bindings.get(system_id, [])[:MAX_BINDINGS],
                rollout,
                actor,
                ip,
                account,
                secret,
            )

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

    def _copy(self, target: Target, data: bytes, name: str) -> str:
        path, digest = target.copy(io.BytesIO(data), name)
        if digest != hashlib.sha256(data).hexdigest():
            raise DeployError("Die Kopie auf dem Server weicht von der Datei ab.")
        return path

    def _run_one(
        self,
        job_id: int,
        system_id: int,
        system: str,
        bindings: list[Binding],
        rollout: Rollout,
        actor: str,
        ip: str,
        account: str,
        password: str,
    ) -> bool:
        """Führt einen Auftrag aus; True, wenn der Server die Anmeldung abgewiesen hat."""
        installer = self._installer
        if not installer.jobs.begin(job_id):
            return False
        done, message, rejected = False, "", False
        target: Target | None = None
        stem = f"portal-{uuid.uuid4().hex}"
        names = (f"{stem}.pfx", f"{stem}.txt")
        copied = False
        try:
            target = installer.target_factory(system, account, password)
            copied = True
            pfx_path = self._copy(target, rollout.pfx, names[0])
            password_path = self._copy(target, rollout.pfx_password.encode("utf-8"), names[1])
            script = rollout_script(
                pfx_path,
                password_path,
                rollout.thumbprint,
                rollout.old_thumbprint,
                bindings,
                remove_old=rollout.remove_old,
                restart_sites=rollout.restart_sites,
            )
            timeout = SCRIPT_TIMEOUT_SECONDS
            if rollout.restart_sites:
                timeout += RESTART_TIMEOUT_SECONDS * len(sites_of(bindings))
            done, message = parse_rollout(
                target.script(script, timeout), bindings, restart_sites=rollout.restart_sites
            )
        except DeployError as exc:
            message = str(exc)
            rejected = exc.auth
        except Exception as exc:  # nie die Rohmeldung: sie kann Zugangsdaten wiederholen
            logger.error(
                "Zertifikat-Auftrag %d: unerwarteter Fehler (%s)", job_id, type(exc).__name__
            )
            message = f"Unerwarteter Fehler ({type(exc).__name__})"
        finally:
            if target is not None:
                if copied:
                    # Das Skript löscht selbst; hier noch einmal, falls es gar nicht lief.
                    for name in names:
                        target.remove(name)
                target.close()
        if done and installer.requery is not None:
            try:
                installer.requery(system_id)
            except Exception as exc:  # nie die Rohmeldung
                logger.warning(
                    "Neuabfrage nach Zertifikat-Auftrag %d: %s", job_id, type(exc).__name__
                )
        installer.jobs.finish(job_id, STATE_OK if done else STATE_FAILED, message, None, "")
        summary = f"{rollout.label} auf {system}: {message}"
        logger.info("Zertifikat-Auftrag %d von %s: %s", job_id, actor, summary)
        installer.record(
            actor, ip, "Zertifikat-Rollout beendet", summary, "ok" if done else "fehlgeschlagen"
        )
        return rejected
