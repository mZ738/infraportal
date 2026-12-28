"""Einstellungen der Anwendung „Automic“ (seit 3.40.0), alle unter Verwaltung."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from ..env import ConfigError, env_bool, env_int, env_str
from ..teams import TeamRule, TeamRuleError, parse_rule_setting, team_for
from .agents import (
    DEFAULT_PARTS_BEFORE_NAME,
    DEFAULT_SEPARATOR,
    MAX_PARTS_BEFORE_NAME,
    MAX_SEPARATOR_LENGTH,
)

DEFAULT_TYPES = ("JOBS", "JOBP", "JSCH")
"""Angezeigt und gemeldet werden Jobs, Workflows und Zeitpläne."""
MAX_STARTABLE = 200
MAX_NAME = 200


@dataclass(frozen=True)
class AutomicSettings:
    url: str = ""
    """Basis der AE REST API bis einschließlich /ae/api/v1; leer = Abruf aus."""
    client: int = 0
    """Mandant, dessen Läufe gelesen und dessen Objekte gestartet werden."""
    token: str = field(default="", repr=False)
    """Token des Automic-Benutzers, gesendet als ``Authorization: Bearer``."""
    verify_tls: bool = True
    awi_url: str = ""
    """Adresse der Weboberfläche für den Knopf „AWI öffnen“; leer = kein Knopf."""
    timeout_seconds: int = 60
    interval_minutes: int = 5
    keep_days: int = 30
    types: tuple[str, ...] = DEFAULT_TYPES
    failed_hours: int = 24
    """So lange bleibt ein fehlgeschlagener Lauf gemeldet, falls kein späterer Lauf gelingt."""
    overdue_factor: int = 3
    overdue_min_minutes: int = 15
    overdue_hours: int = 4
    """Feste Grenze für Läufe ohne Schätzung der Laufzeit."""
    silence_minutes: int = 30
    """Alarm, wenn im Mandanten so lange nichts aktiviert wurde; 0 = aus."""
    absent_factor: int = 2
    absent_grace_minutes: int = 15
    absent_min_runs: int = 5
    absent_max_days: int = 7
    absent_max_spread: int = 100
    """Streuung der Abstände (Quartilsabstand in Prozent des Medians), bis zu der ein Job als
    regelmäßig gilt; darüber bleibt er beim Ausbleiben außen vor."""
    startable: tuple[str, ...] = ()
    """Objekte, die aus dem Portal gestartet werden dürfen (Freigabeliste)."""
    team_rules: tuple[TeamRule, ...] = ()
    """Sachgebiet eines Objekts nach seinem Namen (seit 3.45.0); kein eigenes Feld am Lauf."""
    agent_separator: str = DEFAULT_SEPARATOR
    """Seit 5.0.0: Trennzeichen im Namen eines Agenten (``agents.py``)."""
    agent_parts: int = DEFAULT_PARTS_BEFORE_NAME
    """Seit 5.0.0: So viele Teile stehen vor dem Servernamen; 0 = der ganze Name des Agenten."""

    def team_of(self, name: str) -> str:
        """Sachgebiet nach der ersten passenden Regel, sonst leer („Sachgebiet fehlt“)."""
        return team_for(self.team_rules, name)

    @property
    def enabled(self) -> bool:
        return bool(self.url and self.client > 0 and self.token)

    def __repr__(self) -> str:  # Der Token nie in einer Ausgabe oder einem Log.
        return f"AutomicSettings(url={self.url!r}, client={self.client}, enabled={self.enabled})"


def _url(raw: str | None, key: str, *, path: bool) -> str:
    value = (raw or "").strip().rstrip("/")
    if not value:
        return ""
    parts = urlsplit(value)
    # Der Token geht in jeder Anfrage mit: nur verschlüsselt, ohne Abfrage und Anmeldedaten.
    if parts.scheme != "https" or not parts.hostname or parts.query or parts.fragment:
        raise ConfigError(f"{key}: eine Adresse mit https://, ohne Abfrage")
    if parts.username or parts.password:
        raise ConfigError(f"{key}: ohne Benutzer und Passwort in der Adresse")
    if path and not parts.path.rstrip("/").endswith("/ae/api/v1"):
        raise ConfigError(
            f"{key}: bis einschließlich /ae/api/v1, z. B. https://awi.example/ae/api/v1"
        )
    return value


def _names(raw: str | None, key: str, maximum: int) -> tuple[str, ...]:
    found: list[str] = []
    for part in (raw or "").replace("\n", ",").split(","):
        text = part.strip()
        if not text:
            continue
        if len(text) > MAX_NAME or any(ch.isspace() for ch in text):
            raise ConfigError(f"{key}: ein Name ohne Leerzeichen, höchstens {MAX_NAME} Zeichen")
        if text.upper() not in found:
            found.append(text.upper())
    if len(found) > maximum:
        raise ConfigError(f"{key}: höchstens {maximum} Einträge")
    return tuple(found)


def _team_rules(raw: str | None) -> tuple[TeamRule, ...]:
    try:
        return parse_rule_setting(raw)
    except TeamRuleError as exc:
        raise ConfigError(f"AUTOMIC_TEAM_RULES: {exc}") from None


def _separator(raw: str | None) -> str:
    """Das Trennzeichen im Namen eines Agenten; leer = Vorgabe."""
    value = raw or ""
    if not value.strip():
        return DEFAULT_SEPARATOR
    if len(value) > MAX_SEPARATOR_LENGTH or any(ch.isspace() for ch in value):
        raise ConfigError(
            f"AUTOMIC_AGENT_SEPARATOR: 1 bis {MAX_SEPARATOR_LENGTH} Zeichen ohne Leerzeichen,"
            " z. B. _ oder -"
        )
    return value


def _parts(raw: str | None) -> int:
    """Teile vor dem Servernamen; mit eigener Meldung, weil das Feld einen Namen hat."""
    text = (raw or "").strip()
    if not text:
        return DEFAULT_PARTS_BEFORE_NAME
    # Nur Ziffern: int() nähme auch „+2“, „1_0“ und andere Schreibweisen an.
    if not (text.isascii() and text.isdigit()) or int(text) > MAX_PARTS_BEFORE_NAME:
        raise ConfigError(
            f"AUTOMIC_AGENT_PARTS: eine ganze Zahl von 0 bis {MAX_PARTS_BEFORE_NAME}; 0 = der"
            " ganze Name des Agenten ist der Servername"
        )
    return int(text)


def load_automic_settings(source: Mapping[str, str]) -> AutomicSettings:
    env = dict(source)
    types = _names(env_str(env, "AUTOMIC_TYPES"), "AUTOMIC_TYPES", 50)
    return AutomicSettings(
        url=_url(env_str(env, "AUTOMIC_URL"), "AUTOMIC_URL", path=True),
        client=env_int(env, "AUTOMIC_CLIENT", 0, 0, 9999),
        token=(env_str(env, "AUTOMIC_TOKEN") or "").strip(),
        verify_tls=env_bool(env, "AUTOMIC_VERIFY_TLS", True),
        awi_url=_url(env_str(env, "AUTOMIC_AWI_URL"), "AUTOMIC_AWI_URL", path=False),
        timeout_seconds=env_int(env, "AUTOMIC_TIMEOUT_SECONDS", 60, 5, 600),
        interval_minutes=env_int(env, "AUTOMIC_INTERVAL_MINUTES", 5, 0, 1440),
        keep_days=env_int(env, "AUTOMIC_KEEP_DAYS", 30, 7, 365),
        types=types or DEFAULT_TYPES,
        failed_hours=env_int(env, "AUTOMIC_FAILED_HOURS", 24, 1, 720),
        overdue_factor=env_int(env, "AUTOMIC_OVERDUE_FACTOR", 3, 1, 100),
        overdue_min_minutes=env_int(env, "AUTOMIC_OVERDUE_MIN_MINUTES", 15, 1, 1440),
        overdue_hours=env_int(env, "AUTOMIC_OVERDUE_HOURS", 4, 1, 720),
        silence_minutes=env_int(env, "AUTOMIC_SILENCE_MINUTES", 30, 0, 1440),
        absent_factor=env_int(env, "AUTOMIC_ABSENT_FACTOR", 2, 1, 20),
        absent_grace_minutes=env_int(env, "AUTOMIC_ABSENT_GRACE_MINUTES", 15, 0, 1440),
        absent_min_runs=env_int(env, "AUTOMIC_ABSENT_MIN_RUNS", 5, 3, 1000),
        absent_max_days=env_int(env, "AUTOMIC_ABSENT_MAX_DAYS", 7, 1, 30),
        absent_max_spread=env_int(env, "AUTOMIC_ABSENT_MAX_SPREAD", 100, 0, 1000),
        startable=_names(env_str(env, "AUTOMIC_STARTABLE"), "AUTOMIC_STARTABLE", MAX_STARTABLE),
        team_rules=_team_rules(env_str(env, "AUTOMIC_TEAM_RULES")),
        agent_separator=_separator(env_str(env, "AUTOMIC_AGENT_SEPARATOR")),
        agent_parts=_parts(env_str(env, "AUTOMIC_AGENT_PARTS")),
    )
