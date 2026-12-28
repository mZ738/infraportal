"""Einstellungen des Zertifikatsinventars: Upload und Ablaufbenachrichtigung."""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass, field
from zoneinfo import ZoneInfo

from ..env import ConfigError, env_bool, env_int, env_str
from ..integrations.azuredevops.config import load_parent_id, load_project
from ..integrations.azuredevops.target import TicketTarget
from ..setting_values import MONITOR_NOTIFY_OLD
from .ticket_template import load_template

DEFAULT_SKIP_STATUSES = ("Gelöscht",)
DEFAULT_TICKET_SKIP_STATUSES = ("Gelöscht", "Ersetzt")


@dataclass(frozen=True)
class SmtpConfig:
    host: str
    port: int
    security: str  # "starttls" | "tls" | "none"
    username: str | None
    password: str | None = field(repr=False)
    sender: str
    timeout_seconds: float = 15.0


@dataclass(frozen=True)
class TicketSettings(TicketTarget):
    """Wann und wohin das Inventar Tickets anlegt; die Anbindung selbst ist zentral (AZDO_*).
    Projekt, Zuweisung, übergeordnetes Element und Vorlage (CERT_TICKETS_TEMPLATE) kommen aus
    ``TicketTarget``; ohne Projekt gibt es keine Tickets für Zertifikate."""

    threshold_days: int = 45
    due_days_before_expiry: int = 1
    skip_statuses: tuple[str, ...] = DEFAULT_TICKET_SKIP_STATUSES
    auto: bool = False
    interval_minutes: int = 60


@dataclass(frozen=True)
class MonitorSettings:
    """Prüfung, welches Zertifikat an einer Adresse tatsächlich ausgeliefert wird."""

    enabled: bool = True
    interval_hours: int = 6
    pause_after_days: int = 7
    """Ein Ziel ohne Erfolg über so viele Tage wird pausiert."""
    retry_days: int = 30
    """Ein automatisch pausiertes Ziel wird in diesem Abstand einmal neu versucht (0 = nie)."""
    timeout_seconds: int = 5
    extra_networks: tuple[str, ...] = ()
    """Zusätzlich erlaubte Netze (CIDR) neben den privaten Adressbereichen."""
    skip_statuses: tuple[str, ...] = DEFAULT_TICKET_SKIP_STATUSES
    notify: str = "off"
    """Zertifikatswechsel melden: off oder on (seit 1.32.0; bis 3.21 email, webhook, all)."""


MONITOR_NOTIFY_CHOICES = ("off", "on")


@dataclass(frozen=True)
class CertificatesSettings:
    display_timezone: ZoneInfo
    base_url: str | None
    """Absolute Adresse des Zertifikatsinventars für Links in Benachrichtigungen."""
    max_upload_bytes: int
    notify_thresholds_days: tuple[int, ...]
    notify_enabled: bool
    smtp: SmtpConfig | None
    """Mailserver des Portals; ihn nutzt der Alertmanager für Ziele vom Typ E-Mail."""
    notify_skip_statuses: tuple[str, ...] = DEFAULT_SKIP_STATUSES
    tickets: TicketSettings = TicketSettings()
    monitoring: MonitorSettings = MonitorSettings()


def _parse_thresholds(raw: str | None) -> tuple[int, ...]:
    if raw is None:
        return (30, 14, 7, 1)
    values: set[int] = set()
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            value = int(part)
        except ValueError as exc:
            raise ConfigError(
                "NOTIFY_THRESHOLDS_DAYS muss kommagetrennte Zahlen enthalten"
            ) from exc
        if not 1 <= value <= 3650:
            raise ConfigError("NOTIFY_THRESHOLDS_DAYS: Werte müssen zwischen 1 und 3650 liegen")
        values.add(value)
    if not values:
        raise ConfigError("NOTIFY_THRESHOLDS_DAYS darf nicht leer sein")
    return tuple(sorted(values, reverse=True))


def _parse_list(env: dict[str, str], key: str, default: tuple[str, ...]) -> tuple[str, ...]:
    """Kommagetrennte Liste; gesetzt aber leer bedeutet 'keine Vorgabe'."""
    if key not in env:
        return default
    items: list[str] = []
    for part in env[key].split(","):
        item = " ".join(part.split())
        if not item:
            continue
        if len(item) > 100:
            raise ConfigError(f"{key}: Einträge dürfen höchstens 100 Zeichen lang sein")
        if item not in items:
            items.append(item)
    if len(items) > 100:
        raise ConfigError(f"{key}: höchstens 100 Einträge")
    return tuple(items)


def _parse_smtp(env: dict[str, str]) -> SmtpConfig | None:
    host = env_str(env, "SMTP_HOST")
    if host is None:
        return None
    security = (env_str(env, "SMTP_SECURITY", "starttls") or "starttls").lower()
    if security not in {"starttls", "tls", "none"}:
        raise ConfigError("SMTP_SECURITY muss starttls, tls oder none sein")
    default_port = {"starttls": 587, "tls": 465, "none": 25}[security]
    sender = env_str(env, "SMTP_FROM")
    # Empfänger stehen seit 3.0.0 bei den Zielen des Monitorings (SMTP_TO gibt es seit 3.21.0
    # nicht mehr).
    if sender is None:
        raise ConfigError("SMTP_FROM ist erforderlich, wenn SMTP_HOST gesetzt ist")
    if "@" not in sender or any(c in sender for c in "\r\n"):
        raise ConfigError(f"Ungültige E-Mail-Adresse in der SMTP-Konfiguration: {sender!r}")
    username = env_str(env, "SMTP_USERNAME")
    password = env_str(env, "SMTP_PASSWORD")
    if (username is None) != (password is None):
        raise ConfigError("SMTP_USERNAME und SMTP_PASSWORD müssen gemeinsam gesetzt werden")
    return SmtpConfig(
        host=host,
        port=env_int(env, "SMTP_PORT", default_port, 1, 65535),
        security=security,
        username=username,
        password=password,
        sender=sender,
    )


def _parse_tickets(env: dict[str, str]) -> TicketSettings:
    template_text = env_str(env, "CERT_TICKETS_TEMPLATE")
    # Beim Start prüfen, damit ein Fehler in der Vorlage nicht erst beim Lauf auffällt.
    if template_text is not None:
        load_template(template_text)
    return TicketSettings(
        threshold_days=env_int(env, "CERT_TICKETS_THRESHOLD_DAYS", 45, 1, 3650),
        due_days_before_expiry=env_int(env, "CERT_TICKETS_DUE_DAYS_BEFORE_EXPIRY", 1, 0, 365),
        skip_statuses=_parse_list(env, "CERT_TICKETS_SKIP_STATUSES", DEFAULT_TICKET_SKIP_STATUSES),
        auto=env_bool(env, "CERT_TICKETS_AUTO", False),
        interval_minutes=env_int(env, "CERT_TICKETS_INTERVAL_MINUTES", 60, 1, 1440),
        project=load_project(env, "CERT_TICKETS_PROJECT"),
        assigned_to=env_str(env, "CERT_TICKETS_ASSIGNED_TO"),
        parent_id=load_parent_id(env, "CERT_TICKETS_PARENT_ID"),
        template_text=template_text,
    )


def _parse_networks(raw: str | None, key: str) -> tuple[str, ...]:
    networks: list[str] = []
    for part in (raw or "").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            network = ipaddress.ip_network(part, strict=False)
        except ValueError as exc:
            raise ConfigError(f"{key}: {part!r} ist kein Netz (z. B. 192.0.2.0/24)") from exc
        if network.prefixlen == 0:
            raise ConfigError(f"{key}: {part!r} würde jede Adresse erlauben")
        if str(network) not in networks:
            networks.append(str(network))
    if len(networks) > 100:
        raise ConfigError(f"{key}: höchstens 100 Netze")
    return tuple(networks)


def _parse_monitor_notify(env: dict[str, str]) -> str:
    value = (env_str(env, "MONITOR_NOTIFY", "off") or "off").lower()
    if value in MONITOR_NOTIFY_OLD:
        return "on"
    if value not in MONITOR_NOTIFY_CHOICES:
        raise ConfigError("MONITOR_NOTIFY muss off oder on sein")
    return value


def _parse_monitoring(env: dict[str, str]) -> MonitorSettings:
    return MonitorSettings(
        enabled=env_bool(env, "MONITOR_ENABLED", True),
        interval_hours=env_int(env, "MONITOR_INTERVAL_HOURS", 6, 1, 168),
        pause_after_days=env_int(env, "MONITOR_PAUSE_AFTER_DAYS", 7, 1, 365),
        retry_days=env_int(env, "MONITOR_RETRY_DAYS", 30, 0, 365),
        timeout_seconds=env_int(env, "MONITOR_TIMEOUT_SECONDS", 5, 1, 60),
        extra_networks=_parse_networks(
            env_str(env, "MONITOR_ALLOWED_NETWORKS"), "MONITOR_ALLOWED_NETWORKS"
        ),
        skip_statuses=_parse_list(env, "MONITOR_SKIP_STATUSES", DEFAULT_TICKET_SKIP_STATUSES),
        notify=_parse_monitor_notify(env),
    )


def load_certificates_settings(
    source: dict[str, str], *, display_timezone: ZoneInfo, base_url: str | None
) -> CertificatesSettings:
    return CertificatesSettings(
        display_timezone=display_timezone,
        base_url=base_url,
        max_upload_bytes=env_int(source, "MAX_UPLOAD_BYTES", 1_048_576, 1024, 10_485_760),
        notify_thresholds_days=_parse_thresholds(env_str(source, "NOTIFY_THRESHOLDS_DAYS")),
        notify_enabled=env_bool(source, "NOTIFY_ENABLED", True),
        smtp=_parse_smtp(source),
        notify_skip_statuses=_parse_list(source, "NOTIFY_SKIP_STATUSES", DEFAULT_SKIP_STATUSES),
        tickets=_parse_tickets(source),
        monitoring=_parse_monitoring(source),
    )
