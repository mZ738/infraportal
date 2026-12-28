"""Seit 3.21.0: zwei Übernahmen aus alten Versionen sind entfernt.

Entfallen sind die Ticket-Vorlage als Datei (1.15) und Empfänger/Webhook als
Ziele des Monitorings (2.x) samt der drei Schlüssel ohne Wirkung. Die Erstausstattung aus
portal.env und ENABLED_APPS bleiben, weil sie auch ein frisches Portal einrichten.
"""

from __future__ import annotations

from pathlib import Path

from infraportal import runtime_settings
from infraportal.db import _MIGRATIONS, Database, _split_statements, latest_schema_version
from infraportal.monitoring import service
from infraportal.runtime_settings import (
    DEFINITIONS,
    SECRET_TARGETS,
    SettingsStore,
    resolve_settings,
)

from ..conftest import base_env

GONE = ("SMTP_TO", "WEBHOOK_URL", "WEBHOOK_BEARER_TOKEN")


def test_the_dead_settings_and_their_importers_are_gone() -> None:
    keys = {definition.key for definition in DEFINITIONS}
    assert not keys & set(GONE)
    assert "WEBHOOK_BEARER_TOKEN" not in SECRET_TARGETS
    assert not hasattr(runtime_settings, "import_template_files")
    assert not hasattr(runtime_settings, "LEGACY_TEMPLATE_FILES")
    assert not hasattr(service.MonitoringService, "import_old_targets")
    # Was bleibt, weil es auch ein frisches Portal einrichtet.
    assert hasattr(runtime_settings, "import_env_settings")
    assert hasattr(runtime_settings, "import_enabled_apps")


def test_the_update_removes_stored_values_without_effect(tmp_path: Path) -> None:
    """Ein Stand vor 3.21.0 mit gespeicherten Empfängern und Webhook: Die Migration räumt sie ab,
    alles andere bleibt."""
    database = Database(tmp_path / "alt.sqlite3")
    with database.transaction() as conn:
        for index, migration in enumerate(_MIGRATIONS[:46]):
            for statement in _split_statements(migration):
                conn.execute(statement)
            conn.execute(f"PRAGMA user_version = {index + 1}")
        rows = [
            ("SMTP_TO", "team@example.test"),
            ("WEBHOOK_URL", "enc:v1:irgendwas"),
            ("WEBHOOK_BEARER_TOKEN", "enc:v1:nochwas"),
            ("MONITORING_RECEIVERS_IMPORTED", "2026-01-01T00:00:00+00:00"),
            ("NOTIFY_THRESHOLDS_DAYS", "60,30"),
            ("PORTAL_TITLE", "Bleibt"),
        ]
        conn.executemany(
            "INSERT INTO app_settings (key, value, updated_at, updated_by) VALUES (?, ?, ?, ?)",
            [(key, value, "2026-01-01T00:00:00Z", "test") for key, value in rows],
        )
    assert database.schema_version() == 46
    database.migrate()
    assert database.schema_version() == latest_schema_version() >= 47
    with database.connect() as conn:
        left = {
            row["key"]: row["value"] for row in conn.execute("SELECT key, value FROM app_settings")
        }
    assert left == {"NOTIFY_THRESHOLDS_DAYS": "60,30", "PORTAL_TITLE": "Bleibt"}
    assert SettingsStore(database).values()["PORTAL_TITLE"] == "Bleibt"


def test_old_lines_in_the_environment_do_not_stop_the_start(tmp_path: Path) -> None:
    env = {
        **base_env(tmp_path),
        "SMTP_TO": "team@example.test",
        "WEBHOOK_URL": "https://hooks.example.test/abc",
        "CERT_TICKETS_TEMPLATE_FILE": str(tmp_path / "fehlt.txt"),
    }
    settings, problem = resolve_settings(env)
    assert problem is None
    assert settings.certificates.smtp is None
    stored = SettingsStore(Database(settings.database_path)).values()
    assert not set(stored) & set(GONE)
