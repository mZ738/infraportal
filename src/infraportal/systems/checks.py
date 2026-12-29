"""Prüfungen je Server (seit 2.15.0): Dienste, Support-Ende, Zertifikate, Aufgaben, Neustarts,
Defender.

Jede Prüfung wertet nur aus, was die letzte Meldung enthielt. Fehlt ein Teil (älteres Skript,
fehlende Rechte), gibt es kein Kennzeichen; die Seite des Servers nennt dann, was fehlt.
"""

from __future__ import annotations

import fnmatch
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta, tzinfo

from . import task_results
from .cleared import Cleared
from .config import CheckSettings
from .models import (
    DEFENDER_PRESENT,
    RestartEvent,
    ScheduledTask,
    ServerCertificate,
    Service,
    SystemRecord,
)
from .repositories import SystemRepository
from .runtime_checks import Branch, RuntimeEntry, RuntimeMark
from .runtime_checks import assess as assess_runtimes
from .runtimes import Runtime
from .watch import Unwatched

CERT_WARN_DAYS = 30
"""Zertifikate, die in so vielen Tagen ablaufen, sind hervorgehoben (seit 1.38.0)."""
RESTART_DAYS = 7
"""Unerwartete Neustarts zählen so viele Tage (Ereignis 41 und 6008)."""

# Seit 3.1.0 in task_results.py, damit auch der Verlauf eines Laufs sie nutzt.
TASK_OK_RESULTS = task_results.OK_RESULTS

# Aufgaben, die Windows selbst mitbringt, liegen unter \Microsoft\ (das Skript lässt sie aus).
# Edge legt seine Update-Aufgaben in die Wurzel; auch sie gehören zu Windows (Server 2025).
_WINDOWS_TASK_PREFIXES = ("\\microsoft\\", "\\microsoftedgeupdatetask")


def is_windows_task(path: str) -> bool:
    lowered = path.casefold()
    return lowered.startswith(_WINDOWS_TASK_PREFIXES)


def _matches(patterns: tuple[str, ...], *values: str) -> bool:
    """Eintrag der Ausnahmeliste: Name ohne Groß-/Kleinschreibung, * und ? als Platzhalter."""
    folded = [value.casefold() for value in values if value]
    return any(
        fnmatch.fnmatchcase(value, pattern.casefold()) for pattern in patterns for value in folded
    )


# --- Support-Ende -------------------------------------------------------------------------------
# Quelle: Microsoft Lifecycle (learn.microsoft.com/lifecycle/products/…), abgerufen 2026-11-20.
# Microsoft nennt das Ende als „Folgetag 06:59:59 PT“; hier steht der Patchday davor, der letzte
# Tag mit Updates. ESU (Extended Security Updates) sind kostenpflichtig und nur ein Hinweis.

_SERVERS = (
    ("windows server 2025", "Windows Server 2025", date(2034, 11, 14), None),
    ("windows server 2022", "Windows Server 2022", date(2031, 10, 14), None),
    ("windows server 2019", "Windows Server 2019", date(2029, 1, 9), None),
    ("windows server 2016", "Windows Server 2016", date(2027, 1, 12), date(2030, 1, 8)),
    ("windows server 2012 r2", "Windows Server 2012 R2", date(2023, 10, 10), date(2026, 10, 13)),
    ("windows server 2012", "Windows Server 2012", date(2023, 10, 10), date(2026, 10, 13)),
)
_WINDOWS_10_END = date(2025, 10, 14)
_WINDOWS_11_ENTERPRISE = {
    "21H2": date(2024, 10, 8),
    "22H2": date(2025, 10, 14),
    "23H2": date(2026, 11, 10),
    "24H2": date(2027, 10, 12),
    "25H2": date(2028, 10, 10),
    "26H1": date(2029, 3, 13),
    "26H2": date(2029, 10, 9),
}
_WINDOWS_11_PRO = {
    "21H2": date(2023, 10, 10),
    "22H2": date(2024, 10, 8),
    "23H2": date(2025, 11, 11),
    "24H2": date(2026, 10, 13),
    "25H2": date(2027, 10, 12),
    "26H1": date(2028, 3, 14),
    "26H2": date(2028, 10, 10),
}
SUPPORT_SOURCE = (
    "Microsoft Lifecycle; Debian-Wiki LTS; endoflife.date für die Red-Hat-Familie; Stand 2026-11-20"
)

# Linux (seit 2.16.0). Debian: Ende der LTS (wiki.debian.org/LTS). RHEL, Rocky, AlmaLinux: Ende
# der Maintenance Support Phase laut endoflife.date (Red Hat nennt künftige Termine selbst
# „Annäherungen“). ESU-Feld: bei Debian das Ende der regulären Sicherheitsupdates als Hinweis.
_DEBIAN = {
    "11": (date(2026, 8, 31), "Debian 11 (bullseye)"),
    "12": (date(2028, 6, 30), "Debian 12 (bookworm)"),
    "13": (date(2030, 6, 30), "Debian 13 (trixie)"),
}
_RED_HAT = {
    "8": date(2029, 5, 31),
    "9": date(2032, 5, 31),
    "10": date(2035, 5, 31),
}
_RED_HAT_NAMES = (
    ("red hat enterprise linux", "Red Hat Enterprise Linux"),
    ("rocky linux", "Rocky Linux"),
    ("almalinux", "AlmaLinux"),
)

SUPPORT_ENDED = "ended"
SUPPORT_ENDING = "ending"
SUPPORT_OK = "ok"


@dataclass(frozen=True)
class SupportEnd:
    product: str
    ends: date
    """Letzter Tag mit Sicherheitsupdates (Patchday)."""
    esu_until: date | None = None

    def state(self, today: date, warn_days: int) -> str:
        if today > self.ends:
            return SUPPORT_ENDED
        if (self.ends - today).days <= warn_days:
            return SUPPORT_ENDING
        return SUPPORT_OK


def support_end(
    os_name: str, display_version: str = "", build: str = "", version: str = ""
) -> SupportEnd | None:
    """Support-Ende nach Name, Version (z. B. 24H2) und Build; None, wenn nicht bekannt.

    Server und Windows 10/11 teilen sich Builds (26100 ist Windows Server 2025 und Windows 11
    24H2); deshalb entscheidet der Name. LTSC, IoT und Annual Channel haben eigene Termine und
    bleiben ohne Angabe. Ohne WMI-Rechte kommt der Name aus der Registry, die Windows 11 als
    „Windows 10“ führt: Ab Build 22000 gilt deshalb Windows 11.
    """
    name = " ".join(os_name.casefold().split())
    if not name:
        return None
    major = version.strip().split(".")[0]
    if name.startswith("debian") and major in _DEBIAN:
        ends, product = _DEBIAN[major]
        return SupportEnd(product, ends)
    for needle, product in _RED_HAT_NAMES:
        if name.startswith(needle) and major in _RED_HAT:
            return SupportEnd(f"{product} {major}", _RED_HAT[major])
    for needle, product, ends, esu in _SERVERS:
        if needle in name:
            return SupportEnd(product, ends, esu)
    if any(word in name for word in ("ltsc", "ltsb", "iot")):
        return None
    number = int(build) if build.isdigit() else 0
    if "windows 10" in name and number < 22000:
        return SupportEnd("Windows 10", _WINDOWS_10_END)
    if "windows 11" in name or ("windows 10" in name and number >= 22000):
        version = display_version.strip().upper()
        enterprise = "enterprise" in name or ("education" in name and "pro education" not in name)
        table = _WINDOWS_11_ENTERPRISE if enterprise else _WINDOWS_11_PRO
        if version in table:
            edition = "Enterprise/Education" if enterprise else "Home/Pro"
            return SupportEnd(f"Windows 11 {edition} {version}", table[version])
    return None


# --- Auswertung je Server -----------------------------------------------------------------------


@dataclass(frozen=True)
class Findings:
    stopped_services: tuple[Service, ...] = ()
    starting_services: tuple[Service, ...] = ()
    """Stehen, aber der automatische Start hat noch Versuche offen (seit 3.51.0): nicht
    gemeldet, bis die Versuche verbraucht sind."""
    support: SupportEnd | None = None
    support_state: str = ""
    unknown_certificates: tuple[ServerCertificate, ...] = ()
    expiring_certificates: tuple[ServerCertificate, ...] = ()
    weak_certificates: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    """Schwache Zertifikate nach Fingerabdruck mit ihren Mängeln („RSA 1024 Bit“). Zählt nur im
    Reifegrad; ein Kennzeichen oder einen Alarm gibt es dafür nicht."""
    failed_tasks: tuple[ScheduledTask, ...] = ()
    restarts: tuple[RestartEvent, ...] = ()
    cleared_tasks: tuple[ScheduledTask, ...] = ()
    """Fehlgeschlagen, aber als geklärt markiert (seit 3.63.0, cleared.py): nicht gemeldet."""
    cleared_restarts: tuple[RestartEvent, ...] = ()
    """Unerwartete Neustarts im Fenster, die als geklärt markiert sind (seit 3.63.0)."""
    defender_problems: tuple[str, ...] = ()
    signature_age_days: int | None = None
    bound_thumbprints: frozenset[str] = field(default_factory=frozenset)
    runtimes: tuple[RuntimeEntry, ...] = ()
    """Seit 3.72.0: die Laufzeiten mit ihrem Support-Ende, auch die ohne Befund."""

    @property
    def support_flag(self) -> bool:
        return self.support_state in (SUPPORT_ENDED, SUPPORT_ENDING)

    @property
    def runtime_findings(self) -> tuple[RuntimeEntry, ...]:
        """Ohne Support oder kurz davor, weder ausgenommen noch geklärt."""
        return tuple(entry for entry in self.runtimes if entry.open)

    @property
    def runtime_ended(self) -> bool:
        return any(e.support.state == SUPPORT_ENDED for e in self.runtime_findings)

    @property
    def runtime_ending(self) -> bool:
        return any(e.support.state != SUPPORT_ENDED for e in self.runtime_findings)


def stopped_services(services: list[Service], exclude: tuple[str, ...]) -> tuple[Service, ...]:
    """Automatisch startende Dienste, die stehen: ohne Windows-Dienste, Auslöser-Start und
    Ausnahmen. Seit 2.16.0 auch Linux-Dienste im Zustand „failed“ (Status Failed)."""
    return tuple(
        s
        for s in services
        if (
            (s.start_type == "Automatic" and s.status == "Stopped" and not s.trigger_start)
            or s.status == "Failed"
        )
        and not s.is_windows
        and not _matches(exclude, s.name, s.display_name)
    )


def failed_tasks(tasks: list[ScheduledTask], exclude: tuple[str, ...]) -> tuple[ScheduledTask, ...]:
    """Eingeschaltete Aufgaben, deren letzte Ausführung mit einem Fehler endete."""
    return tuple(
        t
        for t in tasks
        if t.enabled
        and t.last_result is not None
        and (t.last_result & 0xFFFFFFFF) not in TASK_OK_RESULTS
        and not is_windows_task(t.path)
        and not _matches(exclude, t.path, t.name)
    )


def certificate_findings(
    certificates: list[ServerCertificate], bound: frozenset[str], now: datetime
) -> tuple[tuple[ServerCertificate, ...], tuple[ServerCertificate, ...]]:
    """(nicht im Inventar, läuft ab) unter den Zertifikaten mit privatem Schlüssel.

    Selbstsignierte zählen nicht. „Läuft ab“: in höchstens CERT_WARN_DAYS Tagen; ein schon
    abgelaufenes nur, wenn IIS es noch bindet (ein altes Zertifikat neben dem neuen ist normal).
    """
    usable = [c for c in certificates if c.private_key and not c.self_signed]
    unknown = tuple(c for c in usable if c.inventory_id is None)
    limit = now + timedelta(days=CERT_WARN_DAYS)
    expiring = tuple(
        c
        for c in usable
        if c.not_after is not None
        and (now <= c.not_after <= limit or (c.not_after < now and c.thumbprint in bound))
    )
    return unknown, expiring


WeaknessSource = Callable[[Sequence[ServerCertificate]], Mapping[str, tuple[str, ...]]]
"""Zertifikate → Mängel nach Fingerabdruck, nur für die schwachen. Was „schwach“ heißt, weiß das
Zertifikatsinventar; die Oberfläche (``web/maturity_bridge.py``) reicht es herein."""


def in_use(
    certificates: list[ServerCertificate], bound: frozenset[str], now: datetime
) -> list[ServerCertificate]:
    """Worauf „schwach“ geprüft wird: wie bei „läuft ab“ mit privatem Schlüssel und nicht
    selbstsigniert, ein abgelaufenes nur, wenn IIS es noch bindet."""
    return [
        c
        for c in certificates
        if c.private_key
        and not c.self_signed
        and (c.not_after is None or c.not_after >= now or c.thumbprint in bound)
    ]


def defender_problems(
    system: SystemRecord, signature_days: int
) -> tuple[tuple[str, ...], int | None]:
    """Gründe für das Kennzeichen „Defender“ und das Alter der Signaturen bei der Meldung."""
    defender = system.defender
    if defender is None or defender.state != DEFENDER_PRESENT:
        return (), None
    age = None
    if defender.signature_at is not None:
        age = max(0, (system.last_report_at - defender.signature_at).days)
    if defender.passive:
        return (), age
    problems: list[str] = []
    if defender.realtime is False:
        problems.append("Echtzeitschutz aus")
    if age is not None and age > signature_days:
        problems.append(f"Signaturen {age} Tage alt")
    return tuple(problems), age


class CheckService:
    def __init__(
        self,
        repository: SystemRepository,
        settings: CheckSettings,
        pending: Callable[[], dict[int, set[str]]] | None = None,
        unwatched: Callable[[], Mapping[int, Unwatched]] | None = None,
        cleared: Callable[[], Mapping[int, Cleared]] | None = None,
        runtime_marks: Callable[[], Mapping[int, Mapping[Branch, RuntimeMark]]] | None = None,
        *,
        zone: tzinfo = UTC,
        weaknesses: WeaknessSource | None = None,
    ) -> None:
        self._repository = repository
        self._weaknesses = weaknesses
        self.settings = settings
        self._zone = zone
        """Zeitzone des Portals: Das Support-Ende von Betriebssystem und Laufzeiten zählt gegen
        den Tag dort (bis 4.11.0 gegen den Tag in UTC)."""
        self._pending = pending
        """Je Server die Dienste, die der automatische Start noch versucht (seit 3.51.0)."""
        self._unwatched = unwatched
        """Je Server, was von der Überwachung ausgenommen ist (seit 3.51.0, watch.py)."""
        self._cleared = cleared
        """Je Server, was als geklärt markiert ist (seit 3.63.0, cleared.py)."""
        self._runtime_marks = runtime_marks
        """Je Server die geklärten Laufzeiten (seit 3.72.0, runtime_checks.py)."""

    def assess(self, systems: list[SystemRecord], now: datetime) -> dict[int, Findings]:
        repo = self._repository
        return self._assess(
            systems,
            now,
            repo.stopped_automatic_services(),
            repo.tasks(),
            repo.restart_events(now - timedelta(days=RESTART_DAYS)),
            repo.key_certificates(),
            {sid: [b.thumbprint for b in items] for sid, items in repo.iis_bindings().items()},
            repo.runtimes(),
        )

    def assess_one(self, system: SystemRecord, now: datetime) -> Findings:
        repo = self._repository
        sid = system.id
        bindings = repo.iis_bindings(sid)
        return self._assess(
            [system],
            now,
            repo.stopped_automatic_services(sid),
            repo.tasks(sid),
            repo.restart_events(now - timedelta(days=RESTART_DAYS), sid),
            repo.key_certificates(sid),
            {key: [b.thumbprint for b in items] for key, items in bindings.items()},
            repo.runtimes(sid),
        )[sid]

    def _assess(
        self,
        systems: list[SystemRecord],
        now: datetime,
        services: dict[int, list[Service]],
        tasks: dict[int, list[ScheduledTask]],
        events: dict[int, list[RestartEvent]],
        certificates: dict[int, list[ServerCertificate]],
        thumbprints: dict[int, list[str]],
        runtimes: dict[int, list[Runtime]],
    ) -> dict[int, Findings]:
        settings = self.settings
        result: dict[int, Findings] = {}
        today = now.astimezone(self._zone).date()
        waiting = self._pending() if self._pending is not None else {}
        unwatched = self._unwatched() if self._unwatched is not None else {}
        nothing = Unwatched()
        marks = self._cleared() if self._cleared is not None else {}
        no_marks = Cleared()
        runtime_marks = self._runtime_marks() if self._runtime_marks is not None else {}
        bound_by = {sid: frozenset(t for t in items if t) for sid, items in thumbprints.items()}
        used = {
            sid: in_use(items, bound_by.get(sid, frozenset()), now)
            for sid, items in certificates.items()
        }
        weak = (
            self._weaknesses([c for items in used.values() for c in items])
            if self._weaknesses is not None
            else {}
        )
        for system in systems:
            sid = system.id
            if not system.has_report:
                result[sid] = Findings()
                continue
            support = support_end(
                system.os_name, system.os_display_version, system.os_build, system.os_version
            )
            bound = bound_by.get(sid, frozenset())
            unknown, expiring = certificate_findings(certificates.get(sid, []), bound, now)
            problems, age = defender_problems(system, settings.defender_signature_days)
            # Seit 3.51.0: Was der automatische Start noch versucht, meldet die Prüfung nicht.
            held = waiting.get(sid, ())
            # Seit 3.51.0: Was am Server abgewählt ist, fehlt im Ergebnis ganz.
            off = unwatched.get(sid, nothing)
            reported = [s for s in services.get(sid, []) if s.name not in off.services]
            # Seit 3.63.0: Was als geklärt markiert ist, zählt nicht, bis es wieder geschieht.
            done = marks.get(sid, no_marks)
            failing = failed_tasks(
                [t for t in tasks.get(sid, []) if t.path not in off.tasks],
                settings.task_exclude,
            )
            unexpected = tuple(e for e in events.get(sid, ()) if e.event_id in (41, 6008))
            result[sid] = Findings(
                stopped_services=stopped_services(
                    [s for s in reported if s.name not in held], settings.service_exclude
                ),
                starting_services=stopped_services(
                    [s for s in reported if s.name in held], settings.service_exclude
                ),
                support=support,
                support_state=support.state(today, settings.support_warn_days) if support else "",
                unknown_certificates=unknown,
                expiring_certificates=expiring,
                weak_certificates={
                    c.fingerprint_sha256: weak[c.fingerprint_sha256]
                    for c in used.get(sid, ())
                    if c.fingerprint_sha256 in weak
                },
                failed_tasks=tuple(t for t in failing if not done.covers_task(t.path, t.last_run)),
                restarts=tuple(e for e in unexpected if not done.covers_restart(e.occurred_at)),
                cleared_tasks=tuple(t for t in failing if done.covers_task(t.path, t.last_run)),
                cleared_restarts=tuple(e for e in unexpected if done.covers_restart(e.occurred_at)),
                defender_problems=problems,
                signature_age_days=age,
                bound_thumbprints=bound,
                runtimes=assess_runtimes(
                    runtimes.get(sid, ()),
                    today,
                    warn_days=settings.runtime_warn_days,
                    exclude=settings.runtime_exclude,
                    marks=runtime_marks.get(sid),
                    os_name=system.os_name,
                    os_version=system.os_version,
                    os_support=support,
                ),
            )
        return result


__all__ = [
    "CERT_WARN_DAYS",
    "RESTART_DAYS",
    "SUPPORT_ENDED",
    "SUPPORT_ENDING",
    "SUPPORT_OK",
    "SUPPORT_SOURCE",
    "CheckService",
    "CheckSettings",
    "Findings",
    "SupportEnd",
    "is_windows_task",
    "support_end",
]
