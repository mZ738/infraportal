"""Einstellungen der Inventarisierung durch das Portal (seit 1.36.0), alle unter Verwaltung."""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Mapping
from dataclasses import dataclass

from ..env import ConfigError, env_bool, env_int, env_str

AUTH_METHODS = ("negotiate", "ntlm", "kerberos")
MAX_NETWORKS = 100
MAX_FOLDERS = 20
MAX_FOLDER_LENGTH = 240
_FOLDER = re.compile(r"^[A-Za-z]:\\[^" + re.escape('<>:"/|?*,;`$') + "]+$")
# Was PowerShell als einfaches Anführungszeichen liest (siehe software/deploy.py).
_QUOTES = "'" + "".join(chr(code) for code in (0x2018, 0x2019, 0x201A, 0x201B))


@dataclass(frozen=True)
class InventorySettings:
    enabled: bool = False
    username: str = ""
    password: str = ""
    port: int = 5986
    https: bool = True
    verify_tls: bool = True
    auth: str = "negotiate"
    interval_hours: int = 24
    state_minutes: int = 15
    """Abstand des kurzen Laufs (Zustand) in Minuten, seit 3.2.0; 0 = aus."""
    pause_after_days: int = 7
    retry_days: int = 30
    timeout_seconds: int = 30
    parallel: int = 4
    """So viele Server fragt ein Lauf gleichzeitig ab (seit 2.5.0, bis dahin fest 4)."""
    extra_networks: tuple[str, ...] = ()
    folders: tuple[str, ...] = ()
    """Ordner, deren Größe die Abfrage misst (seit 2.11.0); leer = keine."""
    folder_seconds: int = 20
    """Zeit für alle Ordner eines Servers zusammen (seit 2.12.0, in 2.11.0 fest 15)."""
    ssh_user: str = "inventar"
    """Konto auf den Linux-Servern (seit 2.16.0)."""
    ssh_port: int = 22
    ssh_key: str = ""
    """Privater Schlüssel des Portals, eine Zeile (integrations/ssh/client.py); leer = SSH aus."""

    @property
    def has_account(self) -> bool:
        return bool(self.username and self.password)

    @property
    def has_ssh(self) -> bool:
        return bool(self.ssh_user and self.ssh_key)

    def __repr__(self) -> str:  # Passwort und Schlüssel nie in einer Ausgabe oder einem Log.
        return f"InventorySettings(enabled={self.enabled}, username={self.username!r}, ...)"


MAX_EXCLUDES = 200
MAX_EXCLUDE_LENGTH = 260


@dataclass(frozen=True)
class CheckSettings:
    """Prüfungen je Server (seit 2.15.0), Verwaltung → Server / Systeme → „Prüfungen“."""

    support_warn_days: int = 180
    """So viele Tage vor dem Support-Ende des Betriebssystems beginnt das Kennzeichen."""
    defender_signature_days: int = 7
    """Signaturen von Defender, die bei der Meldung älter sind, ergeben ein Kennzeichen."""
    service_exclude: tuple[str, ...] = ()
    """Dienste ohne Kennzeichen „steht“: Name oder Anzeigename, * und ? als Platzhalter."""
    task_exclude: tuple[str, ...] = ()
    """Geplante Aufgaben ohne Kennzeichen: Pfad oder Name, * und ? als Platzhalter."""
    runtime_warn_days: int = 90
    """So viele Tage vor dem Support-Ende einer Laufzeit beginnt das Kennzeichen (seit 3.72.0)."""
    runtime_exclude: tuple[str, ...] = ()
    """Laufzeiten ohne Kennzeichen: Name und Zweig wie „PHP 8.1“, * und ? als Platzhalter."""


def _excludes(raw: str | None, key: str) -> tuple[str, ...]:
    items: list[str] = []
    for part in (raw or "").split(","):
        item = part.strip()
        if not item:
            continue
        if len(item) > MAX_EXCLUDE_LENGTH or any(ord(char) < 32 for char in item):
            raise ConfigError(f"{key}: {item[:40]!r} ist zu lang oder enthält Steuerzeichen")
        if item.casefold() not in (seen.casefold() for seen in items):
            items.append(item)
    if len(items) > MAX_EXCLUDES:
        raise ConfigError(f"{key}: höchstens {MAX_EXCLUDES} Einträge")
    return tuple(items)


def load_check_settings(source: Mapping[str, str]) -> CheckSettings:
    env = dict(source)
    return CheckSettings(
        support_warn_days=env_int(env, "SYSTEMS_SUPPORT_WARN_DAYS", 180, 0, 1825),
        defender_signature_days=env_int(env, "SYSTEMS_DEFENDER_SIGNATURE_DAYS", 7, 1, 90),
        service_exclude=_excludes(
            env_str(env, "SYSTEMS_SERVICE_EXCLUDE"), "SYSTEMS_SERVICE_EXCLUDE"
        ),
        task_exclude=_excludes(env_str(env, "SYSTEMS_TASK_EXCLUDE"), "SYSTEMS_TASK_EXCLUDE"),
        runtime_warn_days=env_int(env, "SYSTEMS_RUNTIME_WARN_DAYS", 90, 0, 1825),
        runtime_exclude=_excludes(
            env_str(env, "SYSTEMS_RUNTIME_EXCLUDE"), "SYSTEMS_RUNTIME_EXCLUDE"
        ),
    )


def _networks(raw: str | None) -> tuple[str, ...]:
    networks: list[str] = []
    for part in (raw or "").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            network = ipaddress.ip_network(part, strict=False)
        except ValueError as exc:
            raise ConfigError(f"INVENTORY_ALLOWED_NETWORKS: {part!r} ist kein Netz") from exc
        if network.prefixlen == 0:
            raise ConfigError("INVENTORY_ALLOWED_NETWORKS: /0 ist nicht erlaubt")
        networks.append(str(network))
    if len(networks) > MAX_NETWORKS:
        raise ConfigError(f"INVENTORY_ALLOWED_NETWORKS: höchstens {MAX_NETWORKS} Netze")
    return tuple(networks)


def _folder_paths(raw: str | None) -> tuple[str, ...]:
    """Lokale Ordner mit Laufwerksbuchstaben, etwa ``C:\\Temp``.

    Die Pfade gehen als Argumente in die PowerShell auf dem Server. Deshalb sind Zeichen,
    die dort etwas bedeuten, gar nicht erst erlaubt; gebraucht werden sie in Ordnernamen nicht.
    """
    folders: list[str] = []
    seen: set[str] = set()
    for part in (raw or "").split(","):
        path = part.strip().rstrip("\\")
        if not part.strip():
            continue
        if (
            not _FOLDER.match(path)
            or len(path) > MAX_FOLDER_LENGTH
            or any(char in _QUOTES or ord(char) < 32 for char in path)
            or any(piece.strip(" .") == "" for piece in path[3:].split("\\"))
        ):
            raise ConfigError(
                f"INVENTORY_FOLDERS: {part.strip()!r} ist kein Ordner wie C:\\Temp"
                " (Laufwerk und Ordner, keine Freigabe, kein ganzes Laufwerk)"
            )
        if path.casefold() not in seen:
            seen.add(path.casefold())
            folders.append(path)
    if len(folders) > MAX_FOLDERS:
        raise ConfigError(f"INVENTORY_FOLDERS: höchstens {MAX_FOLDERS} Ordner")
    return tuple(folders)


def _state_minutes(env: dict[str, str]) -> int:
    minutes = env_int(env, "INVENTORY_STATE_MINUTES", 15, 0, 1440)
    if 0 < minutes < 5:
        raise ConfigError("INVENTORY_STATE_MINUTES: 0 (aus) oder 5 bis 1440")
    return minutes


def load_inventory_settings(source: Mapping[str, str]) -> InventorySettings:
    env = dict(source)
    auth = (env_str(env, "INVENTORY_AUTH") or "negotiate").strip().lower()
    if auth not in AUTH_METHODS:
        raise ConfigError(f"INVENTORY_AUTH: eines von {', '.join(AUTH_METHODS)}")
    https = env_bool(env, "INVENTORY_HTTPS", True)
    return InventorySettings(
        enabled=env_bool(env, "INVENTORY_ENABLED", False),
        username=(env_str(env, "INVENTORY_USER") or "").strip(),
        password=env_str(env, "INVENTORY_PASSWORD") or "",
        port=env_int(env, "INVENTORY_PORT", 5986 if https else 5985, 1, 65535),
        https=https,
        verify_tls=env_bool(env, "INVENTORY_VERIFY_TLS", True),
        auth=auth,
        interval_hours=env_int(env, "INVENTORY_INTERVAL_HOURS", 24, 1, 720),
        state_minutes=_state_minutes(env),
        pause_after_days=env_int(env, "INVENTORY_PAUSE_AFTER_DAYS", 7, 1, 365),
        retry_days=env_int(env, "INVENTORY_RETRY_DAYS", 30, 0, 365),
        timeout_seconds=env_int(env, "INVENTORY_TIMEOUT_SECONDS", 30, 5, 300),
        parallel=env_int(env, "INVENTORY_PARALLEL", 4, 1, 8),
        extra_networks=_networks(env_str(env, "INVENTORY_ALLOWED_NETWORKS")),
        folders=_folder_paths(env_str(env, "INVENTORY_FOLDERS")),
        folder_seconds=env_int(env, "INVENTORY_FOLDER_SECONDS", 20, 5, 600),
        ssh_user=_ssh_user(env_str(env, "INVENTORY_SSH_USER")),
        ssh_port=env_int(env, "INVENTORY_SSH_PORT", 22, 1, 65535),
        ssh_key=(env_str(env, "INVENTORY_SSH_KEY") or "").strip(),
    )


def _ssh_user(raw: str | None) -> str:
    """Name eines Linux-Kontos: Buchstaben, Ziffern, Punkt, Unterstrich, Bindestrich."""
    value = (raw or "inventar").strip() or "inventar"
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9._-]{0,31}", value):
        raise ConfigError("INVENTORY_SSH_USER: ein Kontoname wie inventar (bis 32 Zeichen)")
    return value
