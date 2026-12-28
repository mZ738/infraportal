"""Einstellungen des Monitorings (seit 3.0.0).

Wo das Bündel liegt (Ordner der Konfiguration, Adressen von Prometheus und Alertmanager, Adresse,
unter der Prometheus das Portal abfragt), legt die Installation fest: Docker Compose bzw.
``install.ps1`` setzen es in der Umgebung. Die Schwellen stellt ein Admin im Portal ein.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from ..env import ConfigError, env_bool, env_int, env_str, parse_clock
from ..teams import TeamRule, TeamRuleError, parse_rule_setting


def _url(raw: str | None, key: str) -> str:
    value = (raw or "").strip().rstrip("/")
    if value and not value.startswith(("http://", "https://")):
        raise ConfigError(f"{key}: Adresse mit http:// oder https://")
    return value


_SUB_PATH = re.compile(r"(/[A-Za-z0-9._~-]+)*")


def _public_url(raw: str | None) -> str:
    """Grafana setzt sein Sitzungs-Cookie nur über HTTPS (cookie_secure). Seit 3.39.0 auch mit
    Pfad: Grafana als Unterseite des Portals (``https://portal.example/grafana``)."""
    key = "MONITORING_GRAFANA_PUBLIC_URL"
    value = _url(raw, key)
    if not value:
        return value
    parts = urlsplit(value)
    if (
        not value.startswith("https://")
        or parts.query
        or parts.fragment
        or not _SUB_PATH.fullmatch(parts.path)
    ):
        raise ConfigError(f"{key}: Adresse mit https://, ohne Abfrage, Pfad nur aus Namen")
    return value


@dataclass(frozen=True)
class MonitoringSettings:
    config_dir: str = ""
    """Ordner, in den das Portal die Konfiguration schreibt und den Prometheus und Alertmanager
    lesen."""
    prometheus_url: str = ""
    alertmanager_url: str = ""
    scrape_url: str = ""
    """Adresse, unter der Prometheus die Messwerte des Portals abfragt."""
    blackbox_url: str = ""
    """Adresse des Blackbox Exporters (seit 3.9.0); leer = keine aktiven Prüfungen."""
    grafana_url: str = ""
    """Adresse, unter der das Portal das mitgelieferte Grafana erreicht (seit 3.38.0)."""
    grafana_public_url: str = ""
    """Adresse des Grafana für den Browser (HTTPS); leer = ohne Grafana. Seit 3.39.0 auch eine
    Unterseite des Portals, z. B. ``https://portal.example/grafana``."""
    disk_warn_percent: int = 10
    disk_critical_percent: int = 5
    forecast_critical_days: int = 7
    # Seit 3.60.0: Auslastung. CPU über, freier Arbeitsspeicher unter der Schwelle, jeweils so
    # viele Minuten lang; je Server überschreibbar (systems/load.py).
    cpu_warn_percent: int = 90
    cpu_critical_percent: int = 95
    cpu_warn_minutes: int = 15
    cpu_critical_minutes: int = 30
    memory_warn_percent: int = 10
    memory_critical_percent: int = 5
    memory_warn_minutes: int = 15
    memory_critical_minutes: int = 10
    cpu_dynamic_factor: int = 0
    """Dynamische Warnung (seit 3.60.0): CPU über dem Mittel der letzten 7 Tage plus so vielen
    Standardabweichungen; 0 = aus."""
    cpu_dynamic_min_percent: int = 50
    """Darunter meldet die dynamische Warnung nie, auch wenn der Server sonst fast ruht."""
    cpu_dynamic_minutes: int = 30
    group_wait_seconds: int = 30
    group_interval_minutes: int = 5
    repeat_critical_minutes: int = 60
    repeat_warning_hours: int = 24
    sync_minutes: int = 5
    """Abstand, in dem das Portal die erzeugte Konfiguration prüft und bei Änderung neu lädt."""
    heartbeat_minutes: int = 1
    """Abstand, in dem externe Zulieferer ihren Heartbeat-Lauf melden (seit 3.34.0). Gilt nur
    für Server auf „extern“; die Prüfungen des Bündels laufen weiter jede Minute."""

    push_interval_minutes: int = 1440
    """Erwarteter Abstand einer Push-Prüfung, die keinen eigenen nennt (seit 3.42.0)."""
    push_team_rules: tuple[TeamRule, ...] = ()
    """Sachgebiet neuer Push-Prüfungen nach Name (seit 3.45.0), wenn die Meldung keins nennt."""

    weekly_weekday: int = 0
    """Wochentag der Wochenübersicht (seit 3.44.0): 0 = Montag … 6 = Sonntag."""
    weekly_time: str = "07:00"
    """Uhrzeit der Wochenübersicht (HH:MM) in der Zeitzone des Portals."""
    watchdog: bool = True
    """Unter Windows die Aufgabe eines ausgefallenen Dienstes neu starten (seit 4.13.0,
    ``watchdog.py``)."""

    @property
    def weekly_hour_minute(self) -> tuple[int, int]:
        hour, _, minute = self.weekly_time.partition(":")
        return int(hour), int(minute)

    @property
    def collector_stale_seconds(self) -> int:
        """So lange zählt ein Ergebnis eines Zulieferers: drei ausgebliebene Läufe plus eine
        Minute Spiel. Mit der Vorgabe (jede Minute) sind das die 240 Sekunden von vor 3.34.0."""
        return self.heartbeat_minutes * 180 + 60

    @property
    def enabled(self) -> bool:
        """Das Bündel ist eingerichtet: Ordner und alle drei Adressen sind gesetzt."""
        return bool(
            self.config_dir and self.prometheus_url and self.alertmanager_url and self.scrape_url
        )

    @property
    def probes(self) -> bool:
        """Aktive Prüfungen laufen: Bündel eingerichtet und Blackbox Exporter bekannt."""
        return bool(self.enabled and self.blackbox_url)

    @property
    def grafana(self) -> bool:
        """Grafana gehört zum Bündel (seit 3.38.0): beide Adressen gesetzt."""
        return bool(self.enabled and self.grafana_url and self.grafana_public_url)

    @property
    def grafana_sub_path(self) -> str:
        """Pfad der Unterseite (seit 3.39.0), z. B. ``/grafana``; leer bei eigenem Port oder
        Namen."""
        return urlsplit(self.grafana_public_url).path.rstrip("/")

    @property
    def grafana_local_url(self) -> str:
        """Adresse für die Aufrufe des Portals. Mit Unterseite antwortet Grafana nur unter ihr
        (``serve_from_sub_path``), auch direkt auf seinem Port."""
        return self.grafana_url.rstrip("/") + self.grafana_sub_path

    @property
    def portal_internal_url(self) -> str:
        """Ursprung der Adresse, unter der Prometheus das Portal abfragt. Unter ihr erreicht auch
        Grafana das Portal für Token und Benutzerdaten der Anmeldung."""
        parts = urlsplit(self.scrape_url)
        return f"{parts.scheme}://{parts.netloc}" if parts.netloc else ""

    @property
    def directory(self) -> Path:
        return Path(self.config_dir)


def load_monitoring_settings(source: Mapping[str, str]) -> MonitoringSettings:
    env = dict(source)
    warn = env_int(env, "MONITORING_DISK_WARN_PERCENT", 10, 1, 50)
    critical = env_int(env, "MONITORING_DISK_CRITICAL_PERCENT", 5, 1, 50)
    if critical > warn:
        raise ConfigError(
            "MONITORING_DISK_CRITICAL_PERCENT darf nicht größer sein als "
            "MONITORING_DISK_WARN_PERCENT"
        )
    cpu_warn = env_int(env, "MONITORING_CPU_WARN_PERCENT", 90, 50, 100)
    cpu_critical = env_int(env, "MONITORING_CPU_CRITICAL_PERCENT", 95, 50, 100)
    if cpu_critical < cpu_warn:
        raise ConfigError(
            "MONITORING_CPU_CRITICAL_PERCENT darf nicht kleiner sein als "
            "MONITORING_CPU_WARN_PERCENT"
        )
    memory_warn = env_int(env, "MONITORING_MEMORY_WARN_PERCENT", 10, 1, 50)
    memory_critical = env_int(env, "MONITORING_MEMORY_CRITICAL_PERCENT", 5, 1, 50)
    if memory_critical > memory_warn:
        raise ConfigError(
            "MONITORING_MEMORY_CRITICAL_PERCENT darf nicht größer sein als "
            "MONITORING_MEMORY_WARN_PERCENT"
        )
    return MonitoringSettings(
        config_dir=(env_str(env, "MONITORING_CONFIG_DIR") or "").strip(),
        prometheus_url=_url(env_str(env, "MONITORING_PROMETHEUS_URL"), "MONITORING_PROMETHEUS_URL"),
        alertmanager_url=_url(
            env_str(env, "MONITORING_ALERTMANAGER_URL"), "MONITORING_ALERTMANAGER_URL"
        ),
        scrape_url=_url(env_str(env, "MONITORING_SCRAPE_URL"), "MONITORING_SCRAPE_URL"),
        blackbox_url=_url(env_str(env, "MONITORING_BLACKBOX_URL"), "MONITORING_BLACKBOX_URL"),
        grafana_url=_url(env_str(env, "MONITORING_GRAFANA_URL"), "MONITORING_GRAFANA_URL"),
        grafana_public_url=_public_url(env_str(env, "MONITORING_GRAFANA_PUBLIC_URL")),
        disk_warn_percent=warn,
        disk_critical_percent=critical,
        forecast_critical_days=env_int(env, "MONITORING_FORECAST_CRITICAL_DAYS", 7, 1, 365),
        cpu_warn_percent=cpu_warn,
        cpu_critical_percent=cpu_critical,
        cpu_warn_minutes=env_int(env, "MONITORING_CPU_WARN_MINUTES", 15, 0, 1440),
        cpu_critical_minutes=env_int(env, "MONITORING_CPU_CRITICAL_MINUTES", 30, 0, 1440),
        memory_warn_percent=memory_warn,
        memory_critical_percent=memory_critical,
        memory_warn_minutes=env_int(env, "MONITORING_MEMORY_WARN_MINUTES", 15, 0, 1440),
        memory_critical_minutes=env_int(env, "MONITORING_MEMORY_CRITICAL_MINUTES", 10, 0, 1440),
        cpu_dynamic_factor=env_int(env, "MONITORING_CPU_DYNAMIC_FACTOR", 0, 0, 10),
        cpu_dynamic_min_percent=env_int(env, "MONITORING_CPU_DYNAMIC_MIN_PERCENT", 50, 1, 100),
        cpu_dynamic_minutes=env_int(env, "MONITORING_CPU_DYNAMIC_MINUTES", 30, 0, 1440),
        group_wait_seconds=env_int(env, "MONITORING_GROUP_WAIT_SECONDS", 30, 0, 600),
        group_interval_minutes=env_int(env, "MONITORING_GROUP_INTERVAL_MINUTES", 5, 1, 120),
        repeat_critical_minutes=env_int(env, "MONITORING_REPEAT_CRITICAL_MINUTES", 60, 5, 10080),
        repeat_warning_hours=env_int(env, "MONITORING_REPEAT_WARNING_HOURS", 24, 1, 720),
        sync_minutes=env_int(env, "MONITORING_SYNC_MINUTES", 5, 1, 60),
        heartbeat_minutes=env_int(env, "MONITORING_HEARTBEAT_MINUTES", 1, 1, 60),
        push_interval_minutes=env_int(env, "MONITORING_PUSH_INTERVAL_MINUTES", 1440, 1, 525600),
        push_team_rules=_team_rules(env_str(env, "MONITORING_PUSH_TEAM_RULES")),
        weekly_weekday=env_int(env, "MONITORING_WEEKLY_DAY", 0, 0, 6),
        weekly_time=_weekly_time(env_str(env, "MONITORING_WEEKLY_TIME")),
        watchdog=env_bool(env, "MONITORING_WATCHDOG", True),
    )


def _team_rules(raw: str | None) -> tuple[TeamRule, ...]:
    try:
        return parse_rule_setting(raw)
    except TeamRuleError as exc:
        raise ConfigError(f"MONITORING_PUSH_TEAM_RULES: {exc}") from None


def _weekly_time(raw: str | None) -> str:
    return parse_clock(raw, "MONITORING_WEEKLY_TIME")
