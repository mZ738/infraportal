"""SAP: Stufen der Bewertung, Modelle der gespeicherten Berichte und Wert-Helfer.

Aus ``repository.py`` herausgelöst. Die Prüf- und
Bewertungslogik einer Datenbank steht in ``evaluate.py`` (``SapDatabase``), der Datenzugriff
in ``repository.py``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from .config import SapSettings
from .report import KIND_SYSTEM, KIND_TENANT

if TYPE_CHECKING:
    from .evaluate import SapDatabase

LEVEL_OK, LEVEL_WARN, LEVEL_BAD, LEVEL_STALE, LEVEL_NONE = "ok", "warn", "bad", "stale", "none"
LEVEL_TITLES = {
    LEVEL_OK: "in Ordnung",
    LEVEL_WARN: "Warnung",
    LEVEL_BAD: "Fehler",
    LEVEL_STALE: "veraltet",
    LEVEL_NONE: "ohne Wertung",
}
_ORDER = {LEVEL_BAD: 0, LEVEL_STALE: 1, LEVEL_WARN: 2, LEVEL_NONE: 3, LEVEL_OK: 4}
RATING_TITLES = {1: "Information", 2: "Niedrig", 3: "Mittel", 4: "Hoch", 5: "Fehler"}
"""Bewertung einer Meldung der Datenbank (ALERT_RATING)."""
RATING_BAD = 4
RATING_WARN = 2
SYSTEMDB = "SYSTEMDB"
JOB_STATUS_TITLES = {
    "F": "beendet",
    "A": "abgebrochen",
    "R": "aktiv",
    "Y": "bereit",
    "Z": "freigegeben/angehalten",
    "S": "freigegeben",
    "P": "eingeplant",
}
"""Status in TBTCO (SM37). Seit 3.45.0."""


def worst(levels: list[str]) -> str:
    return min(levels, key=lambda level: _ORDER[level]) if levels else LEVEL_NONE


@dataclass(frozen=True)
class Check:
    """Eine Zeile der Bewertung: was geprüft wurde, das Ergebnis und der Wert dazu."""

    title: str
    level: str
    text: str
    key: str = ""
    """Fester Schlüssel der Prüfung (Name der Abfrage), Label ``check`` der Messwerte."""


@dataclass(frozen=True)
class DayCheck:
    """Ein Tag im Tagescheck: schlechteste Stufe und was einen Befund hatte."""

    level: str
    problems: tuple[str, ...] = ()


@dataclass(frozen=True)
class Backup:
    entry_type: str
    started_at: datetime | None
    state: str
    """Zustand des letzten Laufs dieser Art; leer, wenn nur ein erfolgreicher bekannt ist."""
    last_success_at: datetime | None = None
    """Ende des letzten erfolgreichen Laufs dieser Art."""

    @property
    def level(self) -> str:
        state = self.state.casefold()
        if state in ("successful", ""):
            return LEVEL_OK
        return LEVEL_WARN if state == "running" else LEVEL_BAD

    @property
    def is_log(self) -> bool:
        return self.entry_type.casefold() == "log backup"

    @property
    def is_data(self) -> bool:
        name = self.entry_type.casefold()
        return "data backup" in name or "snapshot" in name


@dataclass(frozen=True)
class Alert:
    alert_time: str
    """Zeit, wie die Datenbank sie liefert (ohne Angabe der Zeitzone)."""
    host: str
    name: str
    details: str
    rating: int
    action: str
    sid: str = ""
    label: str = ""

    @property
    def level(self) -> str:
        if self.rating >= RATING_BAD:
            return LEVEL_BAD
        return LEVEL_WARN if self.rating >= RATING_WARN else LEVEL_OK

    @property
    def rating_title(self) -> str:
        return RATING_TITLES.get(self.rating, str(self.rating))


@dataclass(frozen=True)
class Service:
    host: str
    port: str
    name: str
    status: str

    @property
    def level(self) -> str:
        status = self.status.upper()
        if status == "YES":
            return LEVEL_OK
        return LEVEL_BAD if status == "NO" else LEVEL_WARN


@dataclass(frozen=True)
class License:
    product: str
    expires_at: datetime | None
    """Ablauf, wie die Datenbank ihn liefert; None = unbefristet."""
    permanent: bool
    valid: bool
    locked_down: bool

    def check(self, now: datetime, warn_days: int) -> tuple[str, str]:
        name = self.product or "Lizenz"
        if self.locked_down:
            return LEVEL_BAD, f"{name}: System gesperrt (Lockdown)"
        if not self.valid:
            return LEVEL_BAD, f"{name}: ungültig"
        until = "unbefristet"
        if self.expires_at is not None:
            day = self.expires_at.strftime("%d.%m.%Y")
            left = (self.expires_at - now).days
            if self.expires_at <= now:
                return LEVEL_BAD, f"{name}: abgelaufen am {day}"
            if warn_days and left <= warn_days:
                return LEVEL_WARN, f"{name}: läuft ab am {day} (in {left} Tagen)"
            until = f"gültig bis {day}"
        if not self.permanent:
            return LEVEL_WARN, f"{name}: temporäre Lizenz, {until}"
        return LEVEL_OK, f"{name}: {until}"


@dataclass(frozen=True)
class Certificate:
    """Eigenes Zertifikat der HANA aus einem Zertifikatspeicher (PSE). Seit 3.45.0."""

    pse: str
    subject: str
    issuer: str
    valid_until: datetime | None
    serial: str
    fingerprint: str

    def level(self, now: datetime, warn_days: int) -> str:
        if self.valid_until is None:
            return LEVEL_NONE
        if self.valid_until <= now:
            return LEVEL_BAD
        if warn_days and self.valid_until - now <= timedelta(days=warn_days):
            return LEVEL_WARN
        return LEVEL_OK


@dataclass(frozen=True)
class BackupSize:
    """Ein vollständiges Daten-Backup der letzten 30 Tage: Dauer und Größe. Seit 3.45.0."""

    started_at: datetime | None
    seconds: int | None
    size: int | None
    state: str


def sap_time(text: str) -> datetime | None:
    """„20261206071500“ (Datum und Uhrzeit des SAP-Systems, ohne Zeitzone) als datetime."""
    try:
        return datetime.strptime(text.strip()[:14], "%Y%m%d%H%M%S")
    except ValueError:
        return None


@dataclass(frozen=True)
class Replica:
    site: str
    host: str
    mode: str
    status: str
    details: str


@dataclass(frozen=True)
class SapSystem:
    id: int
    sid: str
    description: str
    environment: str
    created_at: datetime
    databases: tuple[SapDatabase, ...] = ()
    team: str = ""
    """Sachgebiet (seit 3.45.0): Zuordnungsregel nach SID beim ersten Bericht oder von Hand."""

    def level(self, now: datetime, rules: SapSettings) -> str:
        return worst([database.level(now, rules) for database in self.databases])

    @property
    def last_report(self) -> datetime | None:
        return max((d.reported_at for d in self.databases), default=None)

    @property
    def alert_count(self) -> int:
        return sum(len(d.alerts) for d in self.databases)

    @property
    def hosts(self) -> list[str]:
        return sorted({d.host for d in self.databases if d.host})

    @property
    def unlisted_tenants(self) -> list[tuple[str, str]]:
        """Tenants, die die System-DB nennt, die das Skript aber nicht meldet."""
        reported = {d.db_name.casefold() for d in self.databases if d.kind == KIND_TENANT}
        found = {
            (name, state)
            for database in self.databases
            if database.kind == KIND_SYSTEM
            for name, state in database.tenants
            if name.upper() != SYSTEMDB and name.casefold() not in reported
        }
        return sorted(found)


@dataclass(frozen=True)
class JobDay:
    """Jobs eines Tages im Verlauf: Zahl je Status (TBTCO). Seit 3.45.0."""

    day: str
    counts: dict[str, int]

    @property
    def failed(self) -> int:
        return self.counts.get("A", 0)


@dataclass(frozen=True)
class JobFailure:
    client: str
    name: str
    count: str
    ended: datetime | None
    """Ende in der Zeit des SAP-Systems (ohne Zeitzone)."""
    user: str


@dataclass(frozen=True)
class ReportRow:
    received_at: datetime
    collector: str
    script_version: str
    databases: int
    unreachable: int
    query_errors: int


def _number(text: str) -> int | None:
    try:
        return int(text.strip())
    except ValueError:
        return None


def _utc(text: str) -> datetime | None:
    """„2026-11-25 06:00:00“ in UTC, wie das Skript Zeitpunkte liefert; sonst None."""
    try:
        return datetime.strptime(text.strip()[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC)
    except ValueError:
        return None


def _true(text: str) -> bool:
    return text.strip().upper() in ("TRUE", "YES", "1")
