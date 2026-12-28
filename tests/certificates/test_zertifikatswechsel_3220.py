"""Seit 3.22.0: „Zertifikatswechsel melden“ kennt nur noch aus und ein.

Die Wahl zwischen E-Mail, Webhook und beidem wirkte seit 3.0.0
nicht mehr: Der Alertmanager meldet an die Ziele des Monitorings.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from infraportal.certificates.config import MONITOR_NOTIFY_CHOICES
from infraportal.config import load_settings
from infraportal.db import _MIGRATIONS, Database, _split_statements, latest_schema_version
from infraportal.env import ConfigError
from infraportal.runtime_settings import DEFINITIONS, SettingsStore, resolve_settings

from ..conftest import base_env


def test_the_setting_offers_off_and_on() -> None:
    (definition,) = [d for d in DEFINITIONS if d.key == "MONITOR_NOTIFY"]
    assert definition.choices == (("off", "aus"), ("on", "ein"))
    assert definition.default == "off"
    assert MONITOR_NOTIFY_CHOICES == ("off", "on")


@pytest.mark.parametrize(
    ("value", "expected"),
    [("", "off"), ("off", "off"), ("on", "on"), ("ON", "on"), ("email", "on"), ("all", "on")],
)
def test_old_values_still_mean_on(tmp_path: Path, value: str, expected: str) -> None:
    env = {**base_env(tmp_path), "MONITOR_NOTIFY": value}
    assert load_settings(env).certificates.monitoring.notify == expected


def test_nonsense_is_still_refused(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="MONITOR_NOTIFY muss off oder on sein"):
        load_settings({**base_env(tmp_path), "MONITOR_NOTIFY": "sms"})


def test_the_update_rewrites_stored_old_values(tmp_path: Path) -> None:
    database = Database(tmp_path / "alt.sqlite3")
    with database.transaction() as conn:
        for index, migration in enumerate(_MIGRATIONS[:47]):
            for statement in _split_statements(migration):
                conn.execute(statement)
            conn.execute(f"PRAGMA user_version = {index + 1}")
        conn.execute(
            "INSERT INTO app_settings (key, value, updated_at, updated_by) VALUES (?, ?, ?, ?)",
            ("MONITOR_NOTIFY", "Webhook", "2026-01-01T00:00:00Z", "test"),
        )
        conn.execute(
            "INSERT INTO app_settings (key, value, updated_at, updated_by) VALUES (?, ?, ?, ?)",
            ("PORTAL_TITLE", "email", "2026-01-01T00:00:00Z", "test"),
        )
    assert database.schema_version() == 47
    database.migrate()
    assert database.schema_version() == latest_schema_version() >= 48
    values = SettingsStore(database).values()
    assert values["MONITOR_NOTIFY"] == "on"
    assert values["PORTAL_TITLE"] == "email"


def test_an_old_line_in_the_environment_is_taken_over_as_on(tmp_path: Path) -> None:
    settings, problem = resolve_settings({**base_env(tmp_path), "MONITOR_NOTIFY": "email"})
    assert problem is None
    assert settings.certificates.monitoring.notify == "on"
    assert SettingsStore(Database(settings.database_path)).values().get("MONITOR_NOTIFY") == "on"


def test_the_page_offers_only_off_and_on(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from infraportal.host import PortalHost

    from ..conftest import login, settings_page_of

    host = PortalHost(base_env(tmp_path), start_scheduler=False)
    with TestClient(host, base_url="https://portal.example.test") as client:
        login(client)
        page = client.get(f"/admin/settings?app={settings_page_of('MONITOR_NOTIFY')}")
    assert page.status_code == 200
    field = page.text[page.text.index('<select id="MONITOR_NOTIFY"') :]
    field = field[: field.index("</select>")]
    assert field.count("<option") == 3
    assert "Standard (aus)" in field
    assert '<option value="off">aus</option>' in field
    assert '<option value="on">ein</option>' in field
    assert "E-Mail" not in field
    assert "Webhook" not in field
