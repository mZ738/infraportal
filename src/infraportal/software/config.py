"""Einstellungen der Anwendung „Software“ (seit 1.39.0), alle unter Verwaltung."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field

from ..env import ConfigError, env_bool, env_int, env_str
from .windows import InstallWindow, WindowError, parse_windows

NEWLINE = chr(10)
_DRIVE = re.compile(r"^[A-Za-z]:[\\/]")


def is_unc(path: str) -> bool:
    """``\\\\server\\freigabe[\\…]`` mit Server und Freigabe."""
    parts = path.replace("/", "\\").split("\\")
    return path.replace("/", "\\").startswith("\\\\") and len(parts) >= 4 and all(parts[2:4])


def is_local(path: str) -> bool:
    """Absoluter lokaler Pfad: ``/mnt/software`` (Docker) oder ``D:\\Software`` (Windows)."""
    return (path.startswith("/") and not path.startswith("//")) or bool(_DRIVE.match(path))


def normalize_folder(raw: str) -> str:
    """Schrägstriche vereinheitlichen, abschließenden Trenner entfernen."""
    path = raw.strip()
    if path.startswith(("\\\\", "//")):
        return path.replace("/", "\\").rstrip("\\")
    stripped = path.rstrip("/\\")
    # „/“ und „D:\“ behalten ihren Trenner.
    return path if not stripped or stripped.endswith(":") else stripped


@dataclass(frozen=True)
class SoftwareSettings:
    username: str = ""
    password: str = ""
    root: str = ""
    """Ordner, dessen Unterordner automatisch als Produkte gelten; leer = nur einzeln angelegte."""
    scan_interval_hours: int = 24
    timeout_seconds: int = 30
    max_file_mb: int = 2048
    install_timeout_minutes: int = 30
    """Zeitgrenze einer Installation auf dem Server (seit 2.2.0)."""
    sccm_rescan_minutes: int = 10
    """So lange nach dem Anstoßen des SCCM-Clients fragt das Portal den Server neu ab (seit
    3.62.0, ``clientscan``)."""
    auto_maintenance: bool = False
    """Alarme eines Servers während einer Installation stummschalten (nur mit Monitoring)."""
    windows: dict[str, InstallWindow] = field(default_factory=dict)
    """Installationsfenster je Umgebung, Schlüssel klein geschrieben (seit 3.45.0)."""

    @property
    def has_account(self) -> bool:
        return bool(self.username and self.password)

    def __repr__(self) -> str:  # Das Passwort nie in einer Ausgabe oder einem Log.
        return f"SoftwareSettings(username={self.username!r}, root={self.root!r}, ...)"


def load_software_settings(source: Mapping[str, str]) -> SoftwareSettings:
    env = dict(source)
    root = normalize_folder(env_str(env, "SOFTWARE_ROOT") or "")
    if root and not is_unc(root) and not is_local(root):
        raise ConfigError("SOFTWARE_ROOT: \\\\server\\freigabe\\ordner oder ein absoluter Pfad")
    raw_windows = (env_str(env, "SOFTWARE_INSTALL_WINDOWS") or "").replace(NEWLINE, ",")
    try:
        windows = parse_windows(raw_windows.split(","))
    except WindowError as exc:
        raise ConfigError(f"SOFTWARE_INSTALL_WINDOWS: {exc}") from None
    return SoftwareSettings(
        username=(env_str(env, "SOFTWARE_SHARE_USER") or "").strip(),
        password=env_str(env, "SOFTWARE_SHARE_PASSWORD") or "",
        root=root,
        scan_interval_hours=env_int(env, "SOFTWARE_SCAN_HOURS", 24, 1, 720),
        timeout_seconds=env_int(env, "SOFTWARE_TIMEOUT_SECONDS", 30, 5, 300),
        max_file_mb=env_int(env, "SOFTWARE_MAX_FILE_MB", 2048, 1, 16384),
        install_timeout_minutes=env_int(env, "SOFTWARE_INSTALL_TIMEOUT_MINUTES", 30, 1, 240),
        sccm_rescan_minutes=env_int(env, "SOFTWARE_SCCM_RESCAN_MINUTES", 10, 1, 240),
        auto_maintenance=env_bool(env, "SOFTWARE_AUTO_MAINTENANCE", False),
        windows=windows,
    )
