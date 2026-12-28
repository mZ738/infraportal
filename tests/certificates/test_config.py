from __future__ import annotations

import pytest

from infraportal.config import load_settings as load_core_settings
from infraportal.env import ConfigError


def load_settings(env: dict[str, str]):
    return load_core_settings(env).certificates


def test_defaults() -> None:
    settings = load_settings({})
    assert settings.notify_thresholds_days == (30, 14, 7, 1)
    assert settings.smtp is None


def test_thresholds_are_sorted_and_deduplicated() -> None:
    settings = load_settings({"NOTIFY_THRESHOLDS_DAYS": "7, 60,7 ,1"})
    assert settings.notify_thresholds_days == (60, 7, 1)


def test_mail_server_settings() -> None:
    settings = load_settings(
        {
            "SMTP_HOST": "smtp.example.test",
            "SMTP_SECURITY": "tls",
            "SMTP_FROM": "certs@example.test",
            # Seit 3.21.0 ohne Bedeutung: Empfänger und Webhook stehen bei den Zielen des
            # Monitorings. Alte Zeilen stören nicht.
            "SMTP_TO": "kein gültiger Empfänger",
            "WEBHOOK_URL": "file:///etc/passwd",
        }
    )
    assert settings.smtp is not None
    assert (settings.smtp.port, settings.smtp.sender) == (465, "certs@example.test")
    assert not hasattr(settings.smtp, "recipients")
    assert not hasattr(settings, "webhook")


@pytest.mark.parametrize(
    "env",
    [
        {"NOTIFY_THRESHOLDS_DAYS": "abc"},
        {"NOTIFY_THRESHOLDS_DAYS": "0"},
        {"SMTP_HOST": "x"},
        {"SMTP_HOST": "x", "SMTP_FROM": "a@example.test\r\nBcc: z@x"},
        {"SMTP_HOST": "x", "SMTP_FROM": "kein-absender"},
        {"SMTP_HOST": "x", "SMTP_FROM": "a@x.test", "SMTP_USERNAME": "u"},
        {"SMTP_HOST": "x", "SMTP_FROM": "a@x.test", "SMTP_SECURITY": "ssl"},
        {"BASE_URL": "javascript:alert(1)"},
        {"BASE_URL": "https://x.test/pfad"},
        {"DISPLAY_TIMEZONE": "Mars/Olympus"},
        {"COOKIE_SECURE": "vielleicht"},
        {"SESSION_TTL_HOURS": "0"},
        {"BOOTSTRAP_ADMIN_USERNAME": "admin"},
    ],
)
def test_invalid_configuration(env: dict[str, str]) -> None:
    with pytest.raises(ConfigError):
        load_settings(env)


def test_skip_statuses() -> None:
    assert load_settings({}).notify_skip_statuses == ("Gelöscht",)
    settings = load_settings({"NOTIFY_SKIP_STATUSES": "Gelöscht, Außer Betrieb"})
    assert settings.notify_skip_statuses == ("Gelöscht", "Außer Betrieb")
    assert load_settings({"NOTIFY_SKIP_STATUSES": ""}).notify_skip_statuses == ()
