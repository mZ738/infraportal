"""Einstellungen der Anwendung „Schwachstellen“ (seit 3.5.0), alle unter Verwaltung."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import time
from urllib.parse import urlsplit

from ..env import ConfigError, env_bool, env_int, env_str
from ..setting_values import DEFAULT_AUTO_PATTERNS

SEVERITY_INFO, SEVERITY_LOW, SEVERITY_MEDIUM, SEVERITY_HIGH, SEVERITY_CRITICAL = 0, 1, 2, 3, 4
SEVERITY_TITLES = {
    SEVERITY_CRITICAL: "Kritisch",
    SEVERITY_HIGH: "Hoch",
    SEVERITY_MEDIUM: "Mittel",
    SEVERITY_LOW: "Niedrig",
    SEVERITY_INFO: "Info",
}
SEVERITY_KEYS = {"info": 0, "low": 1, "medium": 2, "high": 3, "critical": 4}

MAX_PATTERNS = 100
DEFAULT_FETCH_TIMES = (time(6, 0),)
MAX_FETCH_TIMES = 24


@dataclass(frozen=True)
class VulnerabilitySettings:
    url: str = ""
    """Adresse des Security Center, z. B. https://sc.firma.example; leer = Abruf aus."""
    access_key: str = ""
    secret_key: str = ""
    verify_tls: bool = True
    min_severity: int = SEVERITY_LOW
    fetch_times: tuple[time, ...] = DEFAULT_FETCH_TIMES
    """Uhrzeiten des Abrufs in der Zeitzone der Anzeige (seit 3.14.0, vorher ein Abstand)."""
    keep_fixed_days: int = 90
    plugin_text_max: int = 20000
    include_was: bool = False
    timeout_seconds: int = 120
    due_days: tuple[int, int, int, int] = (90, 30, 14, 7)
    """Frist in Tagen für Niedrig, Mittel, Hoch, Kritisch (Index = Schweregrad - 1)."""
    due_exploit_percent: int = 50
    due_external_percent: int = 50
    auto_patterns: tuple[str, ...] = DEFAULT_AUTO_PATTERNS
    alert_fetch_days: int = 2
    """Alarm, wenn so viele Tage kein Abruf gelang (seit 3.8.0); 0 = kein Alarm."""
    metrics_max: int = 2000
    """So viele Funde höchstens als einzelne Reihe für Prometheus (seit 3.6.0); 0 = keine."""

    @property
    def enabled(self) -> bool:
        return bool(self.url and self.access_key and self.secret_key)

    def __repr__(self) -> str:  # Die Schlüssel nie in einer Ausgabe oder einem Log.
        return f"VulnerabilitySettings(url={self.url!r}, enabled={self.enabled}, ...)"


def _url(raw: str | None) -> str:
    value = (raw or "").strip().rstrip("/")
    if not value:
        return ""
    parts = urlsplit(value)
    # Die Schlüssel gehen in jeder Anfrage mit: nur verschlüsselt, ohne Pfad und Abfrage.
    if parts.scheme != "https" or not parts.hostname or parts.query or parts.fragment:
        raise ConfigError("VULN_SC_URL: eine Adresse mit https://, ohne Abfrage")
    if parts.username or parts.password:
        raise ConfigError("VULN_SC_URL: ohne Benutzer und Passwort in der Adresse")
    return value


def _severity(raw: str | None) -> int:
    value = (raw or "low").strip().lower()
    if value not in SEVERITY_KEYS:
        raise ConfigError("VULN_MIN_SEVERITY: info, low, medium, high oder critical")
    return SEVERITY_KEYS[value]


def _patterns(raw: str | None) -> tuple[str, ...]:
    if raw is None:
        return DEFAULT_AUTO_PATTERNS
    found: list[str] = []
    for part in raw.replace("\n", ",").split(","):
        text = " ".join(part.split())
        if text and text not in found:
            found.append(text)
    if len(found) > MAX_PATTERNS:
        raise ConfigError(f"VULN_AUTO_PATTERNS: höchstens {MAX_PATTERNS} Muster")
    for text in found:
        if len(text) > 200:
            raise ConfigError("VULN_AUTO_PATTERNS: ein Muster hat höchstens 200 Zeichen")
    return tuple(found)


def _fetch_times(raw: str | None) -> tuple[time, ...]:
    if raw is None or not raw.strip():
        return DEFAULT_FETCH_TIMES
    found: set[time] = set()
    for part in raw.replace(";", ",").split(","):
        text = part.strip()
        if not text:
            continue
        hour, colon, minute = text.partition(":")
        valid = colon and hour.isascii() and minute.isascii() and hour.isdigit()
        if not (valid and minute.isdigit() and len(hour) <= 2 and len(minute) == 2):
            raise ConfigError("VULN_FETCH_TIMES: Uhrzeiten als HH:MM, mehrere mit Komma")
        if int(hour) > 23 or int(minute) > 59:
            raise ConfigError("VULN_FETCH_TIMES: Uhrzeiten von 00:00 bis 23:59")
        found.add(time(int(hour), int(minute)))
    if len(found) > MAX_FETCH_TIMES:
        raise ConfigError(f"VULN_FETCH_TIMES: höchstens {MAX_FETCH_TIMES} Uhrzeiten")
    return tuple(sorted(found)) or DEFAULT_FETCH_TIMES


def load_vulnerability_settings(source: Mapping[str, str]) -> VulnerabilitySettings:
    env = dict(source)
    return VulnerabilitySettings(
        url=_url(env_str(env, "VULN_SC_URL")),
        access_key=(env_str(env, "VULN_SC_ACCESS_KEY") or "").strip(),
        secret_key=(env_str(env, "VULN_SC_SECRET_KEY") or "").strip(),
        verify_tls=env_bool(env, "VULN_SC_VERIFY_TLS", True),
        min_severity=_severity(env_str(env, "VULN_MIN_SEVERITY")),
        fetch_times=_fetch_times(env.get("VULN_FETCH_TIMES")),
        keep_fixed_days=env_int(env, "VULN_KEEP_FIXED_DAYS", 90, 1, 3650),
        plugin_text_max=env_int(env, "VULN_PLUGIN_TEXT_MAX", 20000, 500, 200000),
        include_was=env_bool(env, "VULN_INCLUDE_WAS", False),
        timeout_seconds=env_int(env, "VULN_TIMEOUT_SECONDS", 120, 10, 900),
        due_days=(
            env_int(env, "VULN_DUE_LOW", 90, 1, 3650),
            env_int(env, "VULN_DUE_MEDIUM", 30, 1, 3650),
            env_int(env, "VULN_DUE_HIGH", 14, 1, 3650),
            env_int(env, "VULN_DUE_CRITICAL", 7, 1, 3650),
        ),
        due_exploit_percent=env_int(env, "VULN_DUE_EXPLOIT_PERCENT", 50, 1, 100),
        due_external_percent=env_int(env, "VULN_DUE_EXTERNAL_PERCENT", 50, 1, 100),
        auto_patterns=_patterns(env.get("VULN_AUTO_PATTERNS")),
        alert_fetch_days=env_int(env, "VULN_ALERT_FETCH_DAYS", 2, 0, 90),
        metrics_max=env_int(env, "VULN_METRICS_MAX", 2000, 0, 20000),
    )
