"""Reifegrad je Server (seit 3.26.0): eine Kennzahl aus dem, was das Portal ohnehin prüft.

Jede Prüfung ist erfüllt, nicht erfüllt oder nicht anwendbar
(keine Daten, anderes Betriebssystem, Anwendung aus). Der Reifegrad ist der Anteil der erfüllten
an den anwendbaren Prüfungen in Prozent. Alle Prüfungen zählen gleich; das ist eine Setzung,
keine Messung der Wichtigkeit. Die Stufe (Ampel) ist gedeckelt: Fällt eine Prüfung aus
``CAP_TITLES`` durch, ist sie höchstens „mittel“; der Prozentwert bleibt.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass

from ..team_term import Titles, fill
from .checks import SUPPORT_ENDED, Findings
from .health import Health
from .models import DEFENDER_PRESENT, INVENTORY_NONE, SystemRecord
from .patchstate import STATE_CURRENT, STATE_MISSING, STATE_PENDING, STATE_UNKNOWN
from .runtime_support import SUPPORT_UNKNOWN

INVENTORY = "inventar"
PATCH = "patch"
SUPPORT = "support"
RUNTIMES = "laufzeiten"
DISK = "speicher"
SERVICES = "dienste"
CERTIFICATES = "zertifikate"
DEFENDER = "defender"
VULNERABILITIES = "schwachstellen"
DOCUMENTATION = "dokumentation"
OWNER = "verantwortung"
CHECK_TITLES = {
    INVENTORY: "Inventar wird gelesen",
    PATCH: "Patch-Stand aktuell",
    SUPPORT: "Betriebssystem im Support",
    RUNTIMES: "Laufzeiten im Support",
    DISK: "Speicherplatz reicht",
    SERVICES: "Dienste und Aufgaben laufen",
    CERTIFICATES: "Zertifikate gültig und nicht schwach",
    DEFENDER: "Virenschutz in Ordnung",
    VULNERABILITIES: "Keine kritischen oder hohen Schwachstellen",
    DOCUMENTATION: "Dokumentation vorhanden",
    OWNER: "Angaben zum Server vollständig",
}
CHECK_HINTS = Titles(
    {
        INVENTORY: "Die letzte Abfrage des Servers ist gelungen.",
        PATCH: "Letzter Patchday installiert und kein Neustart offen.",
        SUPPORT: "Der Hersteller liefert noch Updates, und das Ende steht nicht kurz bevor.",
        RUNTIMES: (
            "Keine Laufzeit (PHP, Java, .NET, .NET Framework) ist ohne Support oder kurz davor;"
            " ohne Ausnahmen und als geklärt Markiertes."
        ),
        DISK: "Kein Laufwerk ist voll oder läuft laut Prognose bald voll.",
        SERVICES: "Kein automatischer Dienst steht, keine geplante Aufgabe ist gescheitert.",
        CERTIFICATES: (
            "Kein Zertifikat des Servers läuft bald ab, ist abgelaufen oder schwach (kurzer"
            " Schlüssel, Signatur mit SHA-1 oder MD5)."
        ),
        DEFENDER: "Defender aktiv und Signaturen aktuell (nur Windows).",
        VULNERABILITIES: "Kein offener Fund der Stufen Kritisch oder Hoch.",
        DOCUMENTATION: (
            "Ein Dokument beschreibt den Server oder eines seiner Produkte, gezählt wie bei den"
            " Doku-Lücken."
        ),
        OWNER: (
            "Adresse, {TERM.one}, Umgebung, Produkt und eine verantwortliche Person sind am Server"
            " eingetragen."
        ),
    }
)
HIGH_SEVERITY = 3
"""Schweregrade wie im Security Center: 3 = hoch, 4 = kritisch."""
GOOD = 90
FAIR = 70
"""Ab so viel Prozent „gut“ bzw. „mittel“; darunter „schwach“. Eine Setzung."""
BAND_GOOD, BAND_FAIR, BAND_WEAK, BAND_NONE = "gut", "mittel", "schwach", "ohne"
BAND_TITLES = {
    BAND_GOOD: f"gut (ab {GOOD} %)",
    BAND_FAIR: f"mittel (ab {FAIR} %)",
    BAND_WEAK: f"schwach (unter {FAIR} %)",
    BAND_NONE: "ohne Bewertung",
}
CAP_TITLES = {
    VULNERABILITIES: "offene kritische oder hohe Schwachstelle",
    SUPPORT: "Support des Betriebssystems abgelaufen",
    PATCH: "Patchday fehlt",
}
"""Was die Stufe auf „mittel“ deckelt, auch ab ``GOOD`` Prozent."""


DETAIL_TITLES = ("Adresse", "{TERM.one}", "Umgebung", "Produkt", "Verantwortlich")
"""Die Angaben der Prüfung „Angaben zum Server vollständig“ (seit 3.63.0), in dieser Reihenfolge;
„Verantwortlich“ (eine Person, nicht nur Vertretung oder Text) seit 3.66.0."""


@dataclass(frozen=True)
class Details:
    """Was am Server eingetragen ist (Formular des Servers); leer heißt: fehlt."""

    address: bool = False
    """Mindestens eine von Hand eingetragene Adresse."""
    team: str = ""
    environment: str = ""
    products: str = ""
    owner: bool = False
    """Seit 3.66.0: Eine verantwortliche Person ist eingetragen (systems/owners.py)."""

    @property
    def missing(self) -> tuple[str, ...]:
        present = (
            self.address,
            self.team.strip(),
            self.environment.strip(),
            self.products.strip(),
            self.owner,
        )
        return tuple(
            fill(title) for title, value in zip(DETAIL_TITLES, present, strict=True) if not value
        )


@dataclass(frozen=True)
class Rating:
    system: SystemRecord
    results: dict[str, bool | None]
    """Je Prüfung: True erfüllt, False nicht erfüllt, None nicht anwendbar."""
    missing_details: tuple[str, ...] = ()
    """Welche Angaben zum Server fehlen (Prüfung ``OWNER``), mit den Namen aus DETAIL_TITLES."""
    caps: tuple[str, ...] = ()
    """Schlüssel aus CAP_TITLES, die auf den Server zutreffen."""

    @property
    def applicable(self) -> int:
        return sum(1 for value in self.results.values() if value is not None)

    @property
    def passed(self) -> int:
        return sum(1 for value in self.results.values() if value)

    @property
    def score(self) -> int | None:
        """Prozent der erfüllten an den anwendbaren Prüfungen; None, wenn keine anwendbar ist."""
        return round(100 * self.passed / self.applicable) if self.applicable else None

    @property
    def failed(self) -> list[str]:
        return [key for key, value in self.results.items() if value is False]

    @property
    def band(self) -> str:
        score = self.score
        if score is None:
            return BAND_NONE
        if score >= GOOD and not self.caps:
            return BAND_GOOD
        return BAND_FAIR if score >= FAIR else BAND_WEAK

    @property
    def capped(self) -> bool:
        """Der Deckel wirkt: Nach dem Prozentwert allein wäre die Stufe „gut“."""
        return bool(self.caps) and (self.score or 0) >= GOOD

    @property
    def cap_reasons(self) -> tuple[str, ...]:
        """Warum die Stufe trotz des Prozentwerts nur „mittel“ ist; leer, wenn kein Deckel wirkt."""
        return tuple(CAP_TITLES[key] for key in self.caps) if self.capped else ()

    @property
    def cap_note(self) -> str:
        reasons = self.cap_reasons
        return f"höchstens {BAND_FAIR}: {', '.join(reasons)}" if reasons else ""


@dataclass(frozen=True)
class Inputs:
    """Was die Bewertung braucht; alles kommt aus Auswertungen, die es im Portal schon gibt."""

    health: Mapping[int, Health]
    findings: Mapping[int, Findings]
    failed_ids: frozenset[int] | set[int]
    full_ids: frozenset[int] | set[int]
    filling_ids: frozenset[int] | set[int]
    vulnerabilities: Mapping[int, Mapping[int, int]] | None = None
    """Offene Funde je System und Schweregrad; None, wenn die Anwendung nicht läuft."""
    details: Mapping[int, Details] | None = None
    """Angaben je System, wie am Server eingetragen; None, wenn es die Angaben nicht gibt.
    Bis 3.62 zählte hier nur das Team (Sachgebiet)."""
    documented: Collection[int] | None = None
    """Systeme, zu denen es ein Dokument gibt; None, wenn die Anwendung nicht läuft."""


def rate(system: SystemRecord, inputs: Inputs) -> Rating:
    sid = system.id
    reports = system.inventory != INVENTORY_NONE and system.has_report
    health = inputs.health.get(sid)
    findings = inputs.findings.get(sid)
    results: dict[str, bool | None] = dict.fromkeys(CHECK_TITLES)
    if system.inventory != INVENTORY_NONE:
        results[INVENTORY] = sid not in inputs.failed_ids and system.has_report
    if health is not None and health.patch.state != STATE_UNKNOWN:
        # Seit 3.59.0: offene Updates zählen erst mit Fehler oder erreichter Frist dagegen.
        patch = health.patch
        results[PATCH] = patch.state == STATE_CURRENT or (
            patch.state == STATE_PENDING and not patch.urgent
        )
    if findings is not None and findings.support is not None:
        results[SUPPORT] = not findings.support_flag
    if findings is not None and any(
        entry.support.state != SUPPORT_UNKNOWN for entry in findings.runtimes
    ):
        # Eine Laufzeit, deren Support-Ende das Portal nicht kennt, zählt weder noch.
        results[RUNTIMES] = not findings.runtime_findings
    if reports:
        results[DISK] = sid not in inputs.full_ids and sid not in inputs.filling_ids
    if reports and findings is not None:
        results[SERVICES] = not findings.stopped_services and not findings.failed_tasks
        results[CERTIFICATES] = not (findings.expiring_certificates or findings.weak_certificates)
        # Ohne gemeldeten Defender keine Aussage: Anderen Virenschutz erfasst das Portal nicht.
        defender = system.defender
        if defender is not None and defender.state == DEFENDER_PRESENT:
            results[DEFENDER] = not findings.defender_problems
    if inputs.vulnerabilities is not None and sid in inputs.vulnerabilities:
        counts = inputs.vulnerabilities[sid]
        results[VULNERABILITIES] = not any(
            count for severity, count in counts.items() if severity >= HIGH_SEVERITY
        )
    if inputs.documented is not None:
        results[DOCUMENTATION] = sid in inputs.documented
    missing: tuple[str, ...] = ()
    if inputs.details is not None:
        # Ein System ohne Server im Portal hat keine Angaben: alles fehlt.
        missing = inputs.details.get(sid, Details()).missing
        results[OWNER] = not missing
    capping = {
        VULNERABILITIES: results[VULNERABILITIES] is False,
        SUPPORT: findings is not None and findings.support_state == SUPPORT_ENDED,
        PATCH: health is not None and health.patch.state == STATE_MISSING,
    }
    return Rating(system, results, missing, tuple(key for key in CAP_TITLES if capping[key]))


@dataclass(frozen=True)
class CheckTally:
    key: str
    title: str
    hint: str
    passed: int
    failed: int
    skipped: int

    @property
    def percent(self) -> int | None:
        total = self.passed + self.failed
        return round(100 * self.passed / total) if total else None


@dataclass(frozen=True)
class Summary:
    servers: int
    rated: int
    average: int | None
    bands: dict[str, int]
    checks: list[CheckTally]


def summarize(ratings: Iterable[Rating]) -> Summary:
    found = list(ratings)
    scores = [rating.score for rating in found if rating.score is not None]
    bands = dict.fromkeys(BAND_TITLES, 0)
    for rating in found:
        bands[rating.band] += 1
    checks = [
        CheckTally(
            key,
            title,
            CHECK_HINTS[key],
            sum(1 for r in found if r.results[key] is True),
            sum(1 for r in found if r.results[key] is False),
            sum(1 for r in found if r.results[key] is None),
        )
        for key, title in CHECK_TITLES.items()
    ]
    return Summary(
        servers=len(found),
        rated=len(scores),
        average=round(sum(scores) / len(scores)) if scores else None,
        bands=bands,
        checks=checks,
    )


def by_score[T](
    rows: Iterable[T], rating: Callable[[T], Rating | None], *, descending: bool = False
) -> list[T]:
    """Nach dem Prozentwert; ohne Bewertung in beiden Richtungen ans Ende. Bei gleichem Wert
    bleibt die Reihenfolge."""

    def key(row: T) -> tuple[bool, int]:
        found = rating(row)
        score = found.score if found is not None else None
        return score is None, (-score if descending else score) if score is not None else 0

    return sorted(rows, key=key)


def weakest_first(ratings: Iterable[Rating]) -> list[Rating]:
    """Die schwächsten zuerst; ohne Bewertung ans Ende."""
    return by_score(sorted(ratings, key=lambda r: r.system.name.casefold()), lambda r: r)
