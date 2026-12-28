"""Einstellungen der Anmeldung mit dem AD-Konto.

Sie gibt es nur im Portal (Verwaltung > Portal > Anmeldung und Sicherheit).
"""

from __future__ import annotations

from dataclasses import dataclass

from .env import ConfigError, env_bool, env_int, env_str
from .integrations.ldap.settings import AdSettings

LOCAL_LOGIN_MODES = ("admins_only", "all")


@dataclass(frozen=True)
class AdLoginSettings:
    enabled: bool = False
    domains: tuple[str, ...] = ()
    """Erlaubte DNS-Domänen, klein geschrieben."""
    require_groups: tuple[tuple[str, str], ...] = ()
    """(Domäne, Gruppe): Wer in keiner ist, kommt nicht hinein."""
    local_login: str = "admins_only"
    """Anmeldung mit Portal-Passwort, solange die AD-Anmeldung an ist: admins_only oder all."""
    recheck_minutes: int = 15
    """Laufende Sitzungen so oft gegen das AD prüfen; 0 = nur bei der Anmeldung."""

    def local_allowed(self, is_admin: bool) -> bool:
        return not self.enabled or self.local_login == "all" or is_admin


def load_ad_login(env: dict[str, str], ad: AdSettings) -> AdLoginSettings:
    enabled = env_bool(env, "AUTH_AD_ENABLED", False)
    domains = tuple(
        d.strip().strip(".").lower() for d in (env_str(env, "AUTH_AD_DOMAINS") or "").split(",")
    )
    domains = tuple(d for d in domains if d)
    groups: list[tuple[str, str]] = []
    for raw in (env_str(env, "AUTH_AD_REQUIRE_GROUP") or "").split(","):
        raw = raw.strip()
        if not raw:
            continue
        domain, sep, name = raw.partition("\\")
        if not sep or not domain.strip() or not name.strip():
            raise ConfigError(
                "AUTH_AD_REQUIRE_GROUP: je Eintrag dns-domäne\\Gruppe, mit Komma getrennt"
            )
        groups.append((domain.strip().lower(), name.strip()))
    local = (env_str(env, "AUTH_LOCAL_LOGIN") or "admins_only").lower()
    if local not in LOCAL_LOGIN_MODES:
        raise ConfigError(f"AUTH_LOCAL_LOGIN muss {' oder '.join(LOCAL_LOGIN_MODES)} sein")
    settings = AdLoginSettings(
        enabled=enabled,
        domains=domains,
        require_groups=tuple(groups),
        local_login=local,
        recheck_minutes=env_int(env, "AUTH_AD_RECHECK_MINUTES", 15, 0, 24 * 60),
    )
    if enabled:
        if not domains:
            raise ConfigError("AUTH_AD_ENABLED braucht AUTH_AD_DOMAINS")
        if not groups:
            raise ConfigError("AUTH_AD_ENABLED braucht AUTH_AD_REQUIRE_GROUP")
        if not ad.configured:
            raise ConfigError("AUTH_AD_ENABLED braucht den AD-Zugang (AD_BIND_USER)")
    return settings
