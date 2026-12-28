"""Einstellungen der Anwendung „SAP“ (seit 3.13.0), unter Verwaltung."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta

from ..env import ConfigError, env_int, env_str
from ..teams import TeamRule, TeamRuleError, parse_rule_setting

STALE_INTERVALS = 3
"""Bleiben so viele Berichte aus, gilt der Stand einer Datenbank als veraltet."""


# Vorgabe nach ecosio (EDI-Anbieter), SAP selbst veröffentlicht keine solche Liste.
IDOC_ERROR_STATUS = (
    *("02", "04", "05", "07", "09", "11", "20", "21", "23", "26", "27", "29"),
    *("31", "34", "37", "51", "54", "56", "57", "60", "63", "65", "68"),
)


@dataclass(frozen=True)
class SapSettings:
    interval_minutes: int = 5
    """Abstand, in dem das Skript hana-abfrage.py meldet."""
    license_warn_days: int = 30
    """Warnung so viele Tage vor dem Ablauf einer Lizenz; 0 = keine."""
    backup_data_max_hours: int = 26
    """So alt darf das letzte erfolgreiche Daten-Backup höchstens sein; 0 = nicht prüfen."""
    backup_log_max_minutes: int = 60
    """So alt darf das letzte erfolgreiche Log-Backup höchstens sein; 0 = nicht prüfen."""
    team_rules: tuple[TeamRule, ...] = ()
    """Sachgebiet neuer Systeme nach SID (seit 3.45.0); greift beim ersten Bericht."""
    certificate_warn_days: int = 30
    """Warnung so viele Tage vor dem Ablauf eines Zertifikats der HANA (seit 3.45.0); 0 = keine."""
    shortdumps_warn: int = 1
    """Warnung ab so vielen Kurzdumps eines Mandanten am Tag (seit 3.45.0); 0 = nicht bewerten."""
    idoc_error_status: tuple[str, ...] = IDOC_ERROR_STATUS
    """Status von IDocs, die als Fehler zählen (seit 3.45.0). Vorgabe nach ecosio, keine Liste
    von SAP."""

    @property
    def stale_after(self) -> timedelta:
        return timedelta(minutes=self.interval_minutes * STALE_INTERVALS)


def load_sap_settings(source: Mapping[str, str]) -> SapSettings:
    env = dict(source)
    try:
        team_rules = parse_rule_setting(env_str(env, "SAP_TEAM_RULES"))
    except TeamRuleError as exc:
        raise ConfigError(f"SAP_TEAM_RULES: {exc}") from None
    return SapSettings(
        interval_minutes=env_int(env, "SAP_INTERVAL_MINUTES", 5, 1, 1440),
        license_warn_days=env_int(env, "SAP_LICENSE_WARN_DAYS", 30, 0, 365),
        backup_data_max_hours=env_int(env, "SAP_BACKUP_DATA_MAX_HOURS", 26, 0, 8760),
        backup_log_max_minutes=env_int(env, "SAP_BACKUP_LOG_MAX_MINUTES", 60, 0, 10080),
        team_rules=team_rules,
        certificate_warn_days=env_int(env, "SAP_CERT_WARN_DAYS", 30, 0, 365),
        shortdumps_warn=env_int(env, "SAP_SHORTDUMPS_WARN", 1, 0, 100000),
        idoc_error_status=_idoc_status(env_str(env, "SAP_IDOC_ERROR_STATUS")),
    )


def _idoc_status(raw: str | None) -> tuple[str, ...]:
    if raw is None or not raw.strip():
        return SapSettings.idoc_error_status
    found = []
    for part in raw.replace("\n", ",").split(","):
        value = part.strip()
        if not value:
            continue
        if not (value.isascii() and value.isdigit() and len(value) <= 2):
            raise ConfigError(f"SAP_IDOC_ERROR_STATUS: „{value}“ ist kein Status (zwei Ziffern)")
        found.append(value.zfill(2))
    return tuple(dict.fromkeys(found))
