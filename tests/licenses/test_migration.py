"""Seit 3.41.0: Migration 56 legt die Tabellen der Anwendung „Lizenzen und Zugänge“ an, ohne
Daten zu verändern; die Einstellungen lesen die kommafreie Auswahl der Dienstkonten."""

from __future__ import annotations

import logging
import sqlite3
from contextlib import closing
from datetime import date
from pathlib import Path

import pytest

from infraportal.db import _MIGRATIONS, Database, _split_statements
from infraportal.env import ConfigError
from infraportal.licenses import config
from infraportal.licenses.config import load_license_settings
from infraportal.licenses.models import LicenseInput
from infraportal.licenses.repository import LicenseRepository


def test_migration_56_from_a_database_with_data(tmp_path: Path) -> None:
    path = tmp_path / "portal.sqlite3"
    stamp = "2026-12-01T00:00:00Z"
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("PRAGMA foreign_keys = ON")
        for script in _MIGRATIONS[:55]:
            for statement in _split_statements(script):
                conn.execute(statement)
        conn.execute("PRAGMA user_version = 55")
        conn.execute(
            "INSERT INTO systems (name, first_report_at, last_report_at) VALUES ('app01', ?, ?)",
            (stamp, stamp),
        )
        conn.execute(
            "INSERT INTO automic_fetches (started_at, finished_at, ok) VALUES (?, ?, 1)",
            (stamp, stamp),
        )
        conn.execute(
            "INSERT INTO audit_log (at, actor, ip, action, target, outcome)"
            " VALUES (?, 'admin', '', 'Test', 'Ziel', 'ok')",
            (stamp,),
        )

    database = Database(path)
    database.migrate()
    assert database.schema_version() == len(_MIGRATIONS)  # 56, seit 3.42.0 weiter bis 57
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM systems").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM automic_fetches").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM licenses").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM credentials").fetchone()[0] == 0

    repository = LicenseRepository(database)
    number = repository.save_license(
        LicenseInput(product="Editor", ends_on=date(2027, 1, 1), system_ids=(1,))
    )
    assert repository.license(number).systems[0].name == "app01"


def test_selection_without_commas() -> None:
    settings = load_license_settings(
        {
            "LICENSES_AD_OUS": "firma.example/Dienste/Konten,firma.example/Server",
            "LICENSES_AD_GROUPS": "firma.example\\Gruppe-Dienstkonten",
            "LICENSES_AD_PATTERNS": "firma.example\\svc_*\nFIRMA.example\\app_*$",
            "LICENSES_AZDO_PAT_EXPIRES": "01.02.2027",
        }
    )
    assert settings.ad_ous == (
        ("firma.example", ("Dienste", "Konten")),
        ("firma.example", ("Server",)),
    )
    assert settings.ad_groups == (("firma.example", "Gruppe-Dienstkonten"),)
    assert settings.ad_patterns == (("firma.example", "svc_*"), ("firma.example", "app_*$"))
    assert settings.azdo_pat_expires == date(2027, 2, 1)
    assert settings.ad_selected


@pytest.mark.parametrize(
    ("key", "value", "message"),
    [
        ("LICENSES_AD_OUS", "Dienste/Konten", "Domäne"),
        ("LICENSES_AD_OUS", "firma.example", "Domäne/OU"),
        ("LICENSES_AD_GROUPS", "Gruppe-Dienste", "Domäne\\\\Name"),
        ("LICENSES_AD_PATTERNS", "firma.example\\*", "alle Konten"),
        ("LICENSES_AZDO_PAT_EXPIRES", "morgen", "Datum"),
        ("LICENSES_CRITICAL_DAYS", "90", "höchstens so groß"),
    ],
)
def test_invalid_settings(key: str, value: str, message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        load_license_settings({key: value})


def test_connections_and_the_dropped_automic_setting(caplog: pytest.LogCaptureFixture) -> None:
    assert load_license_settings({}).ad_connections is True
    # Seit 3.41.1 entfällt „Token läuft ab am“: Ein alter Wert in portal.env bricht nichts und
    # steht höchstens einmal im Log.
    config._dropped_noted = False
    with caplog.at_level(logging.INFO, logger="infraportal.licenses"):
        settings = load_license_settings(
            {"LICENSES_AD_CONNECTIONS": "false", "LICENSES_AUTOMIC_EXPIRES": "2027-03-01"}
        )
        load_license_settings({"LICENSES_AUTOMIC_EXPIRES": "kaputt"})
    assert settings.ad_connections is False
    assert not hasattr(settings, "automic_token_expires")
    notes = [r for r in caplog.records if "LICENSES_AUTOMIC_EXPIRES" in r.getMessage()]
    assert len(notes) == 1
