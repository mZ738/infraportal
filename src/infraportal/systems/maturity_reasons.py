"""Reifegrad eines Servers in Worten: was fehlt und was sich nicht prüfen ließ.

Für die Seite des Servers. Hier entstehen nur kurze Gründe; wohin ein Punkt führt, hängt an den
Rechten der angemeldeten Person und steht in ``web/rating.py``. Die Gründe nennen Zahlen und
Laufzeiten des Servers, nie Dokumente oder Zertifikate anderer.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from .checks import SUPPORT_ENDED, Findings
from .health import Health
from .maturity import (
    CERTIFICATES,
    CHECK_TITLES,
    DEFENDER,
    DISK,
    DOCUMENTATION,
    HIGH_SEVERITY,
    INVENTORY,
    OWNER,
    PATCH,
    RUNTIMES,
    SERVICES,
    SUPPORT,
    VULNERABILITIES,
    Rating,
)
from .models import INVENTORY_NONE

SKIPPED = {
    INVENTORY: "Inventarisierung steht auf „keine“",
    PATCH: "Patch-Stand nicht beurteilbar",
    SUPPORT: "Support-Ende nicht bekannt",
    RUNTIMES: "keine Laufzeit mit bekanntem Support-Ende gemeldet",
    DISK: "der Server meldet nicht",
    SERVICES: "der Server meldet nicht",
    CERTIFICATES: "der Server meldet nicht",
    DEFENDER: "der Server meldet keinen Defender",
    VULNERABILITIES: "Anwendung Schwachstellen aus oder Server dort nicht zugeordnet",
    DOCUMENTATION: "Anwendung Dokumentation aus",
    OWNER: "Angaben nicht lesbar",
}
"""Warum eine Prüfung nicht anwendbar ist."""


@dataclass(frozen=True)
class Reason:
    key: str
    text: str

    @property
    def title(self) -> str:
        return CHECK_TITLES[self.key]


def _counted(number: int, one: str, many: str) -> str:
    return f"{number} {one if number == 1 else many}"


def _joined(*parts: str) -> str:
    return ", ".join(part for part in parts if part)


@dataclass(frozen=True)
class Facts:
    """Woraus die Gründe entstehen, wie es die Bewertung gesehen hat."""

    findings: Findings
    health: Health
    inventory_error: str = ""
    """Grund der gescheiterten Abfrage in Worten; leer ohne."""
    disk_full: bool = False
    forecast_warn_days: int = 0
    severities: Mapping[int, int] | None = None
    """Offene Funde je Schweregrad; None, wenn die Person die Anwendung nicht sehen darf."""


def _text(key: str, rating: Rating, facts: Facts) -> str:
    system, findings = rating.system, facts.findings
    if key == INVENTORY:
        if facts.inventory_error:
            return f"letzte Abfrage gescheitert ({facts.inventory_error})"
        return "noch keine Daten"
    if key == PATCH:
        return facts.health.patch.title
    if key == SUPPORT and findings.support is not None:
        verb = "abgelaufen am" if findings.support_state == SUPPORT_ENDED else "endet am"
        return f"Support {verb} {findings.support.ends:%d.%m.%Y}"
    if key == RUNTIMES:
        return ", ".join(
            f"{entry.runtime.title} {entry.support.state_title}"
            for entry in findings.runtime_findings
        )
    if key == DISK:
        disk, soonest = system.fullest_disk, facts.health.soonest
        filling = soonest if facts.health.filling(facts.forecast_warn_days) else None
        return _joined(
            f"Laufwerk {disk.name} zu {disk.used_percent} % belegt"
            if facts.disk_full and disk is not None
            else "",
            f"Laufwerk {filling[0]} voll in {_counted(filling[1].days or 0, 'Tag', 'Tagen')}"
            if filling is not None
            else "",
        )
    if key == SERVICES:
        stopped, failed = len(findings.stopped_services), len(findings.failed_tasks)
        return _joined(
            _counted(stopped, "Dienst steht", "Dienste stehen") if stopped else "",
            _counted(failed, "Aufgabe gescheitert", "Aufgaben gescheitert") if failed else "",
        )
    if key == CERTIFICATES:
        expiring, weak = len(findings.expiring_certificates), len(findings.weak_certificates)
        return _joined(
            f"{expiring} läuft ab oder ist abgelaufen" if expiring == 1 else "",
            f"{expiring} laufen ab oder sind abgelaufen" if expiring > 1 else "",
            f"{weak} schwach" if weak else "",
        )
    if key == DEFENDER:
        return ", ".join(findings.defender_problems)
    if key == VULNERABILITIES:
        if facts.severities is None:
            return "offene Funde"
        high = sum(n for level, n in facts.severities.items() if level >= HIGH_SEVERITY)
        return _counted(high, "offener Fund", "offene Funde")
    if key == OWNER:
        verb = "fehlt" if len(rating.missing_details) == 1 else "fehlen"
        return f"{', '.join(rating.missing_details)} {verb}"
    if key == DOCUMENTATION:
        return "kein Dokument zum Server oder zu seinen Produkten"
    return ""


def failed_reasons(rating: Rating, facts: Facts) -> list[Reason]:
    return [Reason(key, _text(key, rating, facts)) for key in rating.failed]


def skipped_reasons(rating: Rating) -> list[Reason]:
    never = rating.system.inventory != INVENTORY_NONE and not rating.system.has_report
    return [
        Reason(key, "noch keine Daten" if never and key in (PATCH, SUPPORT) else SKIPPED[key])
        for key, value in rating.results.items()
        if value is None
    ]
