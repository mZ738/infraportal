"""Einstellungen der Anwendung „Lizenzen und Zugänge“ (seit 3.41.0), alle unter Verwaltung.

Die Auswahl der Dienstkonten im AD steht ohne Kommas, weil Listen-Einstellungen des Portals mit
Komma gespeichert werden (ein Distinguished Name zerfiele dabei):

    OU       firma.example/Dienste/Konten   (Pfad unter der Domäne, wie in „Active Directory-
                                              Benutzer und -Computer“; alles darunter zählt)
    Gruppe   firma.example\\Gruppe-Dienstkonten   (Anmeldename; Mitglieder auch verschachtelt)
    Muster   firma.example\\svc_*            (Anmeldename der Konten mit *)
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date

from ..dates import parse_day
from ..env import ConfigError, env_bool, env_int, env_str

logger = logging.getLogger("infraportal.licenses")
MAX_SELECTORS = 100
_DOMAIN = re.compile(r"^[a-z0-9-]+(\.[a-z0-9-]+)+$")
_OU_NAME = re.compile(r"^[^,=+<>#;\\\"/]{1,64}$")
_GROUP = re.compile(r"^[^,=+<>#;\\\"/*]{1,256}$")
_PATTERN = re.compile(r"^[A-Za-z0-9._$*-]{1,64}$")


@dataclass(frozen=True)
class LicenseSettings:
    warn_days: int = 60
    """Warnung so viele Tage vor dem Ablauf; je Eintrag überschreibbar."""
    critical_days: int = 14
    """Kritisch so viele Tage vor dem Ablauf; je Eintrag überschreibbar."""
    usage_warn_percent: int = 90
    """Warnung, wenn so viel Prozent einer Lizenz genutzt sind."""
    fetch_hours: int = 6
    """Abruf der automatischen Quellen alle so viele Stunden; 0 = nur „Jetzt abrufen“."""
    lockout_minutes: int = 5
    """Sperre der bekannten AD-Konten alle so viele Minuten prüfen (seit 3.42.0); 0 = aus."""
    failures_alert: int = 3
    """Alarm, wenn eine Quelle so oft in Folge scheitert; 0 = kein Alarm."""
    history_days: int = 0
    """Verlauf der Nutzung so viele Tage aufbewahren (seit 3.42.0); 0 = unbegrenzt."""
    report_stale_minutes: int = 1440
    """Per API gemeldete Lizenz gilt als veraltet, wenn so lange keine Meldung kam (seit 3.42.0);
    0 = nie."""
    ad_ous: tuple[tuple[str, tuple[str, ...]], ...] = ()
    """(Domäne, OU-Pfad von oben nach unten): alle Konten darunter zählen."""
    ad_groups: tuple[tuple[str, str], ...] = ()
    """(Domäne, Anmeldename der Gruppe): ihre Mitglieder zählen, auch verschachtelt."""
    ad_patterns: tuple[tuple[str, str], ...] = ()
    """(Domäne, Muster des Anmeldenamens mit *)."""
    ad_base_reads: int = 200
    """Höchstens so viele Konten je Abruf einzeln nachlesen, wenn das berechnete Ablaufdatum des
    Kennworts bei der Suche fehlt."""
    ad_connections: bool = True
    """Auch die AD-Konten der Anbindungen des Portals überwachen (AD-Zugang, Windows-Server,
    Software-Freigaben, Mailserver), soweit sie sich im AD auflösen lassen."""
    azdo_lookup: bool = True
    """Ablauf des eigenen PAT der Azure-DevOps-Anbindung über die PAT-Lifecycle-API lesen."""
    azdo_pat_expires: date | None = None
    """Von Hand eingetragener Ablauf des PAT, falls die API ihn nicht liefert."""

    @property
    def ad_selected(self) -> bool:
        return bool(self.ad_ous or self.ad_groups or self.ad_patterns)


def _items(raw: str | None) -> list[str]:
    found: list[str] = []
    for part in (raw or "").replace("\r", "\n").replace("\n", ",").split(","):
        text = " ".join(part.split())
        if text and text.casefold() not in {value.casefold() for value in found}:
            found.append(text)
    return found


def _domain(value: str, key: str) -> str:
    domain = value.strip().lower().rstrip(".")
    if not _DOMAIN.match(domain):
        raise ConfigError(f"{key}: vorne die Domäne als DNS-Name, z. B. firma.example")
    return domain


def _ous(raw: str | None) -> tuple[tuple[str, tuple[str, ...]], ...]:
    key = "LICENSES_AD_OUS"
    found: list[tuple[str, tuple[str, ...]]] = []
    for text in _items(raw):
        domain, separator, path = text.partition("/")
        names = tuple(part.strip() for part in path.split("/"))
        if not separator or not all(_OU_NAME.match(name) for name in names):
            raise ConfigError(f"{key}: je Eintrag Domäne/OU/…, z. B. firma.example/Dienste/Konten")
        found.append((_domain(domain, key), names))
    if len(found) > MAX_SELECTORS:
        raise ConfigError(f"{key}: höchstens {MAX_SELECTORS} Einträge")
    return tuple(found)


def _named(raw: str | None, key: str, pattern: re.Pattern[str], example: str) -> tuple:
    found: list[tuple[str, str]] = []
    for text in _items(raw):
        domain, separator, name = text.partition("\\")
        name = name.strip()
        if not separator or not pattern.match(name):
            raise ConfigError(f"{key}: je Eintrag Domäne\\Name, z. B. {example}")
        found.append((_domain(domain, key), name))
    if len(found) > MAX_SELECTORS:
        raise ConfigError(f"{key}: höchstens {MAX_SELECTORS} Einträge")
    return tuple(found)


def _patterns(raw: str | None) -> tuple[tuple[str, str], ...]:
    found = _named(raw, "LICENSES_AD_PATTERNS", _PATTERN, "firma.example\\svc_*")
    for _, name in found:
        if name.strip("*") == "":
            raise ConfigError("LICENSES_AD_PATTERNS: ein Muster nur aus * wählt alle Konten")
    return found


def ou_dn(domain: str, path: tuple[str, ...]) -> str:
    """firma.example + (Dienste, Konten) → OU=Konten,OU=Dienste,DC=firma,DC=example"""
    ous = ",".join(f"OU={name}" for name in reversed(path))
    dcs = ",".join(f"DC={label}" for label in domain.split("."))
    return f"{ous},{dcs}"


# Bis 3.41.0 „Token läuft ab am“ der Automic-Anbindung; seit 3.41.1 ein normaler Zugang von Hand.
# Ein alter Wert in portal.env bricht nichts, er wird einmal im Log genannt.
DROPPED_AUTOMIC_KEY = "LICENSES_AUTOMIC_EXPIRES"
_dropped_noted = False


def _note_dropped_automic_setting(env: Mapping[str, str]) -> None:
    global _dropped_noted
    if _dropped_noted or not env.get(DROPPED_AUTOMIC_KEY, "").strip():
        return
    _dropped_noted = True
    logger.info(
        "%s wird seit 3.41.1 nicht mehr gelesen: Der Ablauf des Automic-Tokens ist ein Zugang von"
        " Hand in „Lizenzen und Zugänge“. Die Zeile kann aus portal.env entfernt werden.",
        DROPPED_AUTOMIC_KEY,
    )


def _day(raw: str | None, key: str) -> date | None:
    if raw is None or not raw.strip():
        return None
    try:
        return parse_day(raw)
    except ValueError:
        raise ConfigError(f"{key}: ein Datum als TT.MM.JJJJ oder JJJJ-MM-TT") from None


def load_license_settings(source: Mapping[str, str]) -> LicenseSettings:
    env = dict(source)
    _note_dropped_automic_setting(env)
    warn = env_int(env, "LICENSES_WARN_DAYS", 60, 1, 3650)
    critical = env_int(env, "LICENSES_CRITICAL_DAYS", 14, 0, 3650)
    if critical > warn:
        raise ConfigError("LICENSES_CRITICAL_DAYS: höchstens so groß wie LICENSES_WARN_DAYS")
    return LicenseSettings(
        warn_days=warn,
        critical_days=critical,
        usage_warn_percent=env_int(env, "LICENSES_USAGE_WARN_PERCENT", 90, 1, 100),
        fetch_hours=env_int(env, "LICENSES_FETCH_HOURS", 6, 0, 168),
        lockout_minutes=env_int(env, "LICENSES_LOCKOUT_MINUTES", 5, 0, 1440),
        failures_alert=env_int(env, "LICENSES_FAILURES_ALERT", 3, 0, 100),
        history_days=env_int(env, "LICENSES_HISTORY_DAYS", 0, 0, 36500),
        report_stale_minutes=env_int(env, "LICENSES_REPORT_STALE_MINUTES", 1440, 0, 525600),
        ad_ous=_ous(env_str(env, "LICENSES_AD_OUS")),
        ad_groups=_named(
            env_str(env, "LICENSES_AD_GROUPS"),
            "LICENSES_AD_GROUPS",
            _GROUP,
            "firma.example\\Gruppe-Dienstkonten",
        ),
        ad_patterns=_patterns(env_str(env, "LICENSES_AD_PATTERNS")),
        ad_base_reads=env_int(env, "LICENSES_AD_BASE_READS", 200, 0, 5000),
        ad_connections=env_bool(env, "LICENSES_AD_CONNECTIONS", True),
        azdo_lookup=env_bool(env, "LICENSES_AZDO_LOOKUP", True),
        azdo_pat_expires=_day(
            env_str(env, "LICENSES_AZDO_PAT_EXPIRES"), "LICENSES_AZDO_PAT_EXPIRES"
        ),
    )
