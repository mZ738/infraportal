"""Lizenzen und Zugänge: Begriffe, Modelle und reine Rechnungen auf ihnen.

Aus ``repository.py`` herausgelöst; dort steht der
Datenzugriff (``LicenseRepository``).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime

KIND_SUBSCRIPTION, KIND_MAINTENANCE, KIND_OTHER = "subscription", "maintenance", "other"
LICENSE_KINDS = {
    KIND_SUBSCRIPTION: "Abo",
    KIND_MAINTENANCE: "Kauf mit Wartung",
    KIND_OTHER: "sonstige",
}
CRED_TOKEN, CRED_APIKEY, CRED_SERVICE, CRED_PASSWORD = "token", "apikey", "service", "password"
CREDENTIAL_KINDS = {
    CRED_TOKEN: "Token",
    CRED_APIKEY: "API-Schlüssel",
    CRED_SERVICE: "Dienstkonto",
    CRED_PASSWORD: "Passwort mit Ablauf",
}
SOURCE_MANUAL, SOURCE_AD, SOURCE_AZDO = "manual", "ad", "azdo"
SOURCE_AUTOMIC = "automic"
"""Nur noch für die Übernahme (adopt_automic_token): Bis 3.41.0 legte der Abruf das Token der
Automic-Anbindung als Zugang an; seit 3.41.1 ist es ein normaler Zugang von Hand. Der Wert bleibt
im CHECK der Tabelle credentials (Migration 56), weil ihn zu entfernen die Tabelle neu anlegen
hieße."""
DETAIL_FROM_API = "Ablauf aus der PAT-Lifecycle-API"
DETAIL_BY_HAND = "Ablauf von Hand eingetragen"
SOURCES = {
    SOURCE_MANUAL: "von Hand",
    SOURCE_AD: "AD",
    SOURCE_AZDO: "Azure DevOps",
}
FETCH_LOCKOUT = "adlock"
"""Quelle der Prüfläufe auf Sperre (seit 3.42.0) in license_fetches. Nur Fehler und die erste
gelungene Prüfung danach werden dort eingetragen; sonst stünde alle 5 Minuten eine Zeile da."""
FETCH_TITLES = {SOURCE_AD: "AD", SOURCE_AZDO: "Azure DevOps", FETCH_LOCKOUT: "AD-Sperre"}
REPORT_OK, REPORT_STALE = "ok", "stale"
"""Stand einer per API gemeldeten Lizenz (seit 3.42.0); Lizenzen von Hand haben keinen. Ob das
Skript selbst Erfolg hatte, meldet es als Push-Prüfung an die Anwendung Monitoring."""
REPORTABLE_FIELDS = ("product", "vendor", "license_number", "ends_on")
"""Seit 3.46.0: Felder, die eine Meldung per API bei jedem Lauf setzt und die das Formular dann
sperrt (neben gekauft und genutzt). Mandant und Sachgebiet setzt sie nur, solange sie leer sind."""


@dataclass(frozen=True)
class SystemRef:
    id: int
    name: str


@dataclass(frozen=True)
class FigurePoint:
    """Ein Punkt im Verlauf einer weiteren Kennzahl (seit 3.50.0)."""

    at: datetime
    name: str
    value: int


def current_figures(points: Sequence[FigurePoint]) -> list[FigurePoint]:
    """Aus dem Verlauf (neueste zuerst) je Kennzahl der aktuelle Punkt, nach Name sortiert."""
    latest: dict[str, FigurePoint] = {}
    for point in points:
        latest.setdefault(point.name, point)
    return sorted(latest.values(), key=lambda point: point.name.casefold())


@dataclass(frozen=True)
class UsagePoint:
    """Ein Punkt im Verlauf der Nutzung einer Lizenz (seit 3.42.0)."""

    at: datetime
    purchased: int | None
    used: int | None

    @property
    def percent(self) -> int | None:
        if not self.purchased or self.used is None:
            return None
        return round(self.used * 100 / self.purchased)


@dataclass(frozen=True)
class License:
    id: int
    product: str
    vendor: str
    kind: str
    purchased: int | None
    used: int | None
    starts_on: date | None
    ends_on: date | None
    contract: str
    notice: str
    responsible: str
    note: str
    warn_days: int | None
    critical_days: int | None
    created_at: datetime
    updated_at: datetime
    systems: tuple[SystemRef, ...] = ()
    source: str = ""
    """Seit 3.42.0: Herkunft einer per API gemeldeten Lizenz (frei, vom Skript); leer = von Hand."""
    source_key: str = ""
    reported_at: datetime | None = None
    pool_id: int | None = None
    """Seit 3.43.0: Lizenzpool, dem die Lizenz angehört; ``None`` = keiner."""
    team: str = ""
    """Seit 3.44.0: Sachgebiet (Vorschlagsliste „Sachgebiet“); leer = nicht gepflegt."""
    tenants: str = ""
    """Seit 3.46.0: Mandanten (Vorschlagsliste „Mandant“), mehrere mit Komma; leer = keiner."""
    license_number: str = ""
    """Seit 3.46.0: Lizenznummer des Herstellers."""
    report_fields: tuple[str, ...] = ()
    """Seit 3.46.0: Felder aus REPORTABLE_FIELDS, die die letzte Meldung geliefert hat."""

    @property
    def reported(self) -> bool:
        """Gekauft und genutzt kommen aus einer Meldung und sind im Formular gesperrt."""
        return bool(self.source)

    def locked(self, name: str) -> bool:
        """Feld im Formular gesperrt, weil die Meldung es liefert (seit 3.46.0)."""
        return self.reported and (name in ("purchased", "used") or name in self.report_fields)

    @property
    def kind_title(self) -> str:
        return LICENSE_KINDS.get(self.kind, self.kind)

    @property
    def label(self) -> str:
        return f"{self.product} ({self.vendor})" if self.vendor else self.product


@dataclass(frozen=True)
class Credential:
    id: int
    name: str
    kind: str
    service: str
    owner: str
    expires_on: date | None
    source: str
    source_key: str
    detail: str
    disabled: bool
    missing: bool
    last_seen_at: datetime | None
    note: str
    warn_days: int | None
    critical_days: int | None
    created_at: datetime
    updated_at: datetime
    systems: tuple[SystemRef, ...] = ()
    locked: bool = False
    """AD-Konto gesperrt (zu viele falsche Kennwörter), Stand der letzten Prüfung (seit 3.42.0)."""
    locked_since: datetime | None = None
    lock_checked_at: datetime | None = None
    team: str = ""
    """Seit 3.44.0: Sachgebiet."""

    @property
    def lock_alert(self) -> bool:
        """Gesperrt und gemeldet: deaktivierte und verschwundene Konten melden nichts."""
        return self.locked and not self.disabled and not self.missing

    @property
    def kind_title(self) -> str:
        return CREDENTIAL_KINDS.get(self.kind, self.kind)

    @property
    def source_title(self) -> str:
        return SOURCES.get(self.source, self.source)

    @property
    def automatic(self) -> bool:
        return self.source != SOURCE_MANUAL


@dataclass(frozen=True)
class LicenseInput:
    product: str
    vendor: str = ""
    kind: str = KIND_OTHER
    purchased: int | None = None
    used: int | None = None
    starts_on: date | None = None
    ends_on: date | None = None
    contract: str = ""
    notice: str = ""
    responsible: str = ""
    note: str = ""
    warn_days: int | None = None
    critical_days: int | None = None
    system_ids: tuple[int, ...] = ()
    pool_id: int | None = None
    team: str = ""
    tenants: str = ""
    license_number: str = ""


@dataclass(frozen=True)
class Pool:
    """Lizenzpool (seit 3.43.0): Mitglieder teilen sich den gekauften Bestand."""

    id: int
    name: str
    responsible: str
    note: str
    usage_warn_percent: int | None
    created_at: datetime
    updated_at: datetime
    member_ids: tuple[int, ...] = ()
    team: str = ""
    """Seit 3.44.0: Sachgebiet des Pools."""


@dataclass(frozen=True)
class PoolInput:
    name: str
    responsible: str = ""
    note: str = ""
    usage_warn_percent: int | None = None
    member_ids: tuple[int, ...] = ()
    team: str = ""


@dataclass(frozen=True)
class CredentialInput:
    """Was das Formular ändert. Bei einem Zugang aus einer Quelle zählen nur ``manual_only``."""

    name: str
    kind: str = CRED_TOKEN
    service: str = ""
    owner: str = ""
    expires_on: date | None = None
    note: str = ""
    warn_days: int | None = None
    critical_days: int | None = None
    system_ids: tuple[int, ...] = ()
    team: str = ""


@dataclass(frozen=True)
class FoundCredential:
    """Ein Zugang, wie ihn eine Quelle liefert."""

    source: str
    source_key: str
    name: str
    kind: str
    service: str
    expires_on: date | None
    detail: str = ""
    disabled: bool = False
    owner: str = field(default="", compare=False)
    """Nur beim ersten Anlegen übernommen; danach pflegt man den Besitzer im Portal."""


@dataclass(frozen=True)
class ReportedLicense:
    """Eine Lizenz, wie ein Skript sie meldet (seit 3.42.0). ``None`` bei gekauft/genutzt heißt
    „nicht ermittelt“: Der letzte bekannte Wert bleibt.

    Seit 3.46.0 optional Stammdaten: ``product``, ``vendor``, ``license_number`` und ``ends_on``
    setzt jede Meldung (``None`` = nicht geliefert, dann bleibt der Wert und ist im Formular
    wieder frei); ``tenants`` und ``team`` nur, solange der Eintrag dort leer ist. ``tenants`` ist
    schon der Eintrag der Vorschlagsliste (licenses/api.py ordnet zu)."""

    key: str
    name: str
    purchased: int | None
    used: int | None
    product: str | None = None
    vendor: str | None = None
    license_number: str | None = None
    ends_on: date | None = None
    tenants: str | None = None
    team: str | None = None
    figures: tuple[tuple[str, int], ...] = ()
    """Seit 3.50.0: weitere benannte Zahlen (Name, Wert), nur zum Ansehen samt Verlauf."""

    def given(self) -> dict[str, str | None]:
        """Die gelieferten Felder aus REPORTABLE_FIELDS als Spalte → Wert in der Datenbank."""
        values = {
            "product": self.product,
            "vendor": self.vendor,
            "license_number": self.license_number,
            "ends_on": _iso(self.ends_on),
        }
        return {
            name: value
            for name, value in values.items()
            if value is not None and name in REPORTABLE_FIELDS
        }


@dataclass(frozen=True)
class Fetch:
    id: int
    source: str
    started_at: datetime
    finished_at: datetime
    ok: bool
    rows: int
    message: str


def _iso(value: date | None) -> str | None:
    return value.isoformat() if value is not None else None


def merge_history(histories: Sequence[Sequence[UsagePoint]]) -> list[UsagePoint]:
    """Verlauf eines Pools aus dem seiner Mitglieder (seit 3.43.0), neueste zuerst.

    An jedem Zeitpunkt, an dem sich ein Mitglied ändert, gilt je Mitglied der letzte Stand:
    gekauft ist der höchste Wert (Mitglieder ohne Wert zählen nicht), genutzt die Summe (ohne Wert
    = 0; haben alle keinen Wert, ist genutzt leer). Gleiche aufeinanderfolgende Stände fallen weg.
    Maßgeblich sind die heutigen Mitglieder; wer früher dazugehörte, zählt nicht."""
    events = sorted(
        ((point.at, member, point) for member, points in enumerate(histories) for point in points),
        key=lambda event: (event[0], event[1]),
    )
    current: dict[int, UsagePoint] = {}
    merged: list[UsagePoint] = []
    for index, (moment, member, point) in enumerate(events):
        current[member] = point
        if index + 1 < len(events) and events[index + 1][0] == moment:
            continue  # erst nach allen Änderungen zum selben Zeitpunkt
        purchased_values = [p.purchased for p in current.values() if p.purchased is not None]
        used_values = [p.used for p in current.values() if p.used is not None]
        combined = UsagePoint(
            moment,
            max(purchased_values) if purchased_values else None,
            sum(used_values) if used_values else None,
        )
        if merged and (merged[-1].purchased, merged[-1].used) == (
            combined.purchased,
            combined.used,
        ):
            continue
        merged.append(combined)
    merged.reverse()
    return merged
