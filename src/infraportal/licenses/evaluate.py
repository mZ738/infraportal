"""Bewertung der Lizenzen und Zugänge (seit 3.41.0): Fristen, Auslastung, Quellen.

Ablauf: Warnung ab ``warn_days`` Tagen vor dem Ablauf, kritisch ab ``critical_days`` und
danach; je Eintrag überschreibbar. Lizenzen zusätzlich: Warnung ab ``usage_warn_percent``
genutzt, kritisch, wenn mehr genutzt als gekauft ist. Deaktivierte und nicht mehr gefundene
Zugänge melden nichts.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from ..db import utc_now
from .config import LicenseSettings
from .models import REPORT_OK, REPORT_STALE, Credential, License, Pool
from .repository import LicenseRepository

LEVEL_OK, LEVEL_WARNING, LEVEL_CRITICAL = "ok", "warning", "critical"
LEVEL_TITLES = {LEVEL_OK: "in Ordnung", LEVEL_WARNING: "Warnung", LEVEL_CRITICAL: "kritisch"}


@dataclass(frozen=True)
class Due:
    """Ablauf eines Eintrags: Tage bis dahin (negativ = abgelaufen) und Stufe."""

    days: int | None
    level: str
    warn_days: int
    critical_days: int

    @property
    def expired(self) -> bool:
        return self.days is not None and self.days < 0


@dataclass(frozen=True)
class Usage:
    percent: int | None
    level: str


@dataclass(frozen=True)
class LicenseView:
    item: License
    due: Due
    usage: Usage
    report: str = ""
    """Seit 3.42.0: ok oder stale bei gemeldeten Lizenzen; leer bei Lizenzen von Hand.
    Geht nicht in die Stufe ein (die gilt Ablauf und Auslastung), hat eigene Alarme."""

    @property
    def level(self) -> str:
        return _worst(self.due.level, self.usage.level)


@dataclass(frozen=True)
class PoolView:
    """Lizenzpool (seit 3.43.0): gekauft gemeinsam, genutzt zusammengezählt.

    ``mismatch``: Die Mitglieder nennen verschiedene Werte für gekauft; dann gilt der höchste und
    der Pool steht mindestens auf Warnung. ``without_used``: Mitglieder ohne genutzt (zählen 0)."""

    item: Pool
    members: list[LicenseView]
    purchased: int | None
    used: int | None
    usage: Usage
    mismatch: bool
    without_used: list[License]
    warn_percent: int

    @property
    def level(self) -> str:
        return _worst(self.usage.level, LEVEL_WARNING if self.mismatch else LEVEL_OK)


@dataclass(frozen=True)
class CredentialView:
    item: Credential
    due: Due

    @property
    def level(self) -> str:
        return self.due.level


@dataclass(frozen=True)
class Evaluation:
    licenses: list[LicenseView] = field(default_factory=list)
    credentials: list[CredentialView] = field(default_factory=list)
    failures: dict[str, int] = field(default_factory=dict)
    pools: list[PoolView] = field(default_factory=list)

    @property
    def due_licenses(self) -> list[LicenseView]:
        return [view for view in self.licenses if view.due.level != LEVEL_OK]

    @property
    def usage_licenses(self) -> list[LicenseView]:
        """Lizenzen ab der Warnschwelle; Mitglieder eines Pools nie (dort zählt der Pool)."""
        return [view for view in self.licenses if view.usage.level != LEVEL_OK]

    @property
    def usage_pools(self) -> list[PoolView]:
        """Pools mit Warnung oder kritisch (Auslastung oder abweichendes gekauft)."""
        return [view for view in self.pools if view.level != LEVEL_OK]

    def pool_of(self, license_id: int) -> PoolView | None:
        return next((view for view in self.pools if license_id in view.item.member_ids), None)

    @property
    def due_credentials(self) -> list[CredentialView]:
        return [view for view in self.credentials if view.due.level != LEVEL_OK]

    def count(self, level: str) -> int:
        return sum(
            1 for view in [*self.licenses, *self.credentials, *self.pools] if view.level == level
        )

    @property
    def expired(self) -> int:
        """Abgelaufen und gemeldet; deaktivierte und verschwundene Zugänge zählen nicht."""
        return sum(
            1
            for view in [*self.licenses, *self.credentials]
            if view.due.expired and view.due.level != LEVEL_OK
        )

    @property
    def overbooked(self) -> int:
        return sum(
            1 for view in [*self.licenses, *self.pools] if view.usage.level == LEVEL_CRITICAL
        )

    @property
    def stale_licenses(self) -> list[LicenseView]:
        """Gemeldete Lizenzen, deren letzte Meldung zu alt ist (seit 3.42.0)."""
        return [view for view in self.licenses if view.report == REPORT_STALE]

    @property
    def locked_credentials(self) -> list[Credential]:
        """Gesperrte AD-Konten (seit 3.42.0); deaktivierte und verschwundene melden nichts."""
        return [view.item for view in self.credentials if view.item.lock_alert]


def _worst(*levels: str) -> str:
    if LEVEL_CRITICAL in levels:
        return LEVEL_CRITICAL
    if LEVEL_WARNING in levels:
        return LEVEL_WARNING
    return LEVEL_OK


def due(
    expires: date | None,
    today: date,
    settings: LicenseSettings,
    warn: int | None = None,
    critical: int | None = None,
    *,
    silent: bool = False,
) -> Due:
    warn_days = settings.warn_days if warn is None else warn
    critical_days = settings.critical_days if critical is None else critical
    if expires is None:
        return Due(None, LEVEL_OK, warn_days, critical_days)
    days = (expires - today).days
    if silent:
        level = LEVEL_OK
    elif days <= critical_days:
        level = LEVEL_CRITICAL
    elif days <= warn_days:
        level = LEVEL_WARNING
    else:
        level = LEVEL_OK
    return Due(days, level, warn_days, critical_days)


def usage(item: License, settings: LicenseSettings) -> Usage:
    return _usage(item.purchased, item.used, settings.usage_warn_percent)


def _usage(purchased: int | None, used: int | None, warn_percent: int) -> Usage:
    if purchased is None or used is None:
        return Usage(None, LEVEL_OK)
    if used > purchased:
        percent = round(used * 100 / purchased) if purchased else None
        return Usage(percent, LEVEL_CRITICAL)
    if purchased <= 0:
        return Usage(None, LEVEL_OK)
    percent = round(used * 100 / purchased)
    if used * 100 >= warn_percent * purchased:
        return Usage(percent, LEVEL_WARNING)
    return Usage(percent, LEVEL_OK)


def pool_view(item: Pool, members: list[LicenseView], settings: LicenseSettings) -> PoolView:
    """Bewertung eines Pools aus seinen (schon bewerteten) Mitgliedern."""
    bought = {view.item.purchased for view in members if view.item.purchased is not None}
    purchased = max(bought) if bought else None
    used_values = [view.item.used for view in members if view.item.used is not None]
    used = sum(used_values) if used_values else None
    warn = item.usage_warn_percent or settings.usage_warn_percent
    return PoolView(
        item=item,
        members=members,
        purchased=purchased,
        used=used,
        usage=_usage(purchased, used, warn),
        mismatch=len(bought) > 1,
        without_used=[view.item for view in members if view.item.used is None],
        warn_percent=warn,
    )


def report_state(item: License, settings: LicenseSettings, now: datetime) -> str:
    if not item.reported:
        return ""
    if settings.report_stale_minutes and (
        item.reported_at is None
        or now - item.reported_at > timedelta(minutes=settings.report_stale_minutes)
    ):
        return REPORT_STALE
    return REPORT_OK


def evaluate(
    repository: LicenseRepository,
    settings: LicenseSettings,
    today: date,
    now: datetime | None = None,
) -> Evaluation:
    moment = now or utc_now()
    licenses = [
        LicenseView(
            item,
            due(item.ends_on, today, settings, item.warn_days, item.critical_days),
            # Seit 3.43.0: Im Pool zählt die Auslastung des Pools; das Mitglied behält die
            # Prozentzahl zur Anzeige, meldet aber nichts. Der Ablauf meldet weiter.
            _quiet(usage(item, settings)) if item.pool_id is not None else usage(item, settings),
            report_state(item, settings, moment),
        )
        for item in repository.licenses()
    ]
    pools = [
        pool_view(item, [view for view in licenses if view.item.pool_id == item.id], settings)
        for item in repository.pools()
    ]
    credentials = [
        CredentialView(
            item,
            due(
                item.expires_on,
                today,
                settings,
                item.warn_days,
                item.critical_days,
                silent=item.disabled or item.missing,
            ),
        )
        for item in repository.credentials()
    ]
    return Evaluation(licenses, credentials, repository.failures_in_a_row(), pools)


def _quiet(value: Usage) -> Usage:
    return Usage(value.percent, LEVEL_OK)
