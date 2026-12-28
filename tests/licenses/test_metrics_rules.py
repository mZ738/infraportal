"""Seit 3.41.0: Fristen, Auslastung, Messwerte und Alarmregeln der Lizenzen und Zugänge."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pytest

from infraportal.db import Database, utc_now
from infraportal.licenses.config import LicenseSettings
from infraportal.licenses.evaluate import LEVEL_CRITICAL, LEVEL_OK, LEVEL_WARNING, due, evaluate
from infraportal.licenses.metrics import license_families
from infraportal.licenses.models import CredentialInput, FoundCredential, LicenseInput
from infraportal.licenses.repository import LicenseRepository
from infraportal.monitoring.config import MonitoringSettings
from infraportal.monitoring.rules import (
    CREDENTIAL_EXPIRES,
    CREDENTIAL_LOCKED,
    LICENSE_EXPIRES,
    LICENSE_NEARLY_FULL,
    LICENSE_OVERBOOKED,
    LICENSE_POOL_MISMATCH,
    LICENSE_REPORT_STALE,
    LICENSE_SOURCE_FAILS,
    RuleInputs,
    rule_file,
)

TODAY = date(2026, 12, 3)
SETTINGS = LicenseSettings()


@pytest.mark.parametrize(
    ("days", "level"),
    [
        (100, LEVEL_OK),
        (61, LEVEL_OK),
        (60, LEVEL_WARNING),
        (15, LEVEL_WARNING),
        (14, LEVEL_CRITICAL),
        (0, LEVEL_CRITICAL),
        (-3, LEVEL_CRITICAL),
    ],
)
def test_default_deadlines(days: int, level: str) -> None:
    assert due(TODAY + timedelta(days=days), TODAY, SETTINGS).level == level


def test_own_deadlines_and_silence() -> None:
    assert due(TODAY + timedelta(days=80), TODAY, SETTINGS, 90, 30).level == LEVEL_WARNING
    assert due(TODAY + timedelta(days=20), TODAY, SETTINGS, 90, 30).level == LEVEL_CRITICAL
    assert due(TODAY + timedelta(days=20), TODAY, SETTINGS, None, 5).level == LEVEL_WARNING
    assert due(TODAY - timedelta(days=1), TODAY, SETTINGS, silent=True).level == LEVEL_OK
    assert due(None, TODAY, SETTINGS).days is None


def fill(tmp_path: Path) -> LicenseRepository:
    database = Database(tmp_path / "portal.sqlite3")
    database.migrate()
    with database.transaction() as conn:
        conn.execute(
            "INSERT INTO systems (name, first_report_at, last_report_at)"
            " VALUES ('app01', '2026-12-01T00:00:00Z', '2026-12-01T00:00:00Z')"
        )
    repository = LicenseRepository(database)
    server = repository.systems()[0].id
    repository.save_license(
        LicenseInput(
            product="Editor Pro",
            vendor="Beispiel GmbH",
            purchased=10,
            used=12,
            ends_on=TODAY + timedelta(days=10),
            responsible="Team Arbeitsplatz",
            system_ids=(server,),
        )
    )
    repository.save_license(LicenseInput(product="Datenbank", purchased=100, used=95))
    repository.save_license(LicenseInput(product="Ruhig", ends_on=TODAY + timedelta(days=300)))
    repository.save_credential(
        CredentialInput(name="Token Backup", expires_on=TODAY - timedelta(days=2), owner="Ops")
    )
    repository.apply_source(
        "ad",
        [
            FoundCredential(
                "ad",
                "firma.example\\svc_aus",
                "svc_aus",
                "service",
                "AD",
                TODAY - timedelta(days=5),
                disabled=True,
            )
        ],
        complete=True,
        now=utc_now(),
    )
    return repository


def test_evaluation_counts(tmp_path: Path) -> None:
    result = evaluate(fill(tmp_path), SETTINGS, TODAY)
    levels = {view.item.product: view.level for view in result.licenses}
    assert levels == {
        "Editor Pro": LEVEL_CRITICAL,
        "Datenbank": LEVEL_WARNING,
        "Ruhig": LEVEL_OK,
    }
    assert result.overbooked == 1
    # Der deaktivierte AD-Zugang meldet nichts, auch abgelaufen nicht.
    assert [view.item.name for view in result.due_credentials] == ["Token Backup"]
    assert result.expired == 1


def test_metrics_name_only_affected_entries(tmp_path: Path) -> None:
    families = {f.name: f for f in license_families(evaluate(fill(tmp_path), SETTINGS, TODAY))}
    text = "\n".join(f.render() for f in families.values())
    assert 'portal_licenses_entries{kind="lizenz",level="critical"} 1' in text
    assert 'name="Editor Pro (Beispiel GmbH)"' in text
    assert 'servers="app01"' in text
    assert 'responsible="Team Arbeitsplatz"' in text
    assert 'name="Token Backup"' in text
    assert "Ruhig" not in text
    assert "svc_aus" not in text
    assert "portal_licenses_usage_percent{" in text
    assert 'level="critical"' in text


def test_rules_only_with_the_app(tmp_path: Path) -> None:
    base = RuleInputs(
        settings=MonitoringSettings(),
        base_url="https://portal.example.test",
        forecast_warn_days=14,
        systems=False,
        certificates=False,
        endpoints=False,
    )
    names = {r["alert"] for g in rule_file(base)["groups"] for r in g["rules"]}
    assert LICENSE_EXPIRES not in names
    inputs = RuleInputs(**{**base.__dict__, "licenses": True, "licenses_failures": 3})
    groups = {g["name"]: g["rules"] for g in rule_file(inputs)["groups"]}
    rules = groups["portal-lizenzen"]
    found = {(r["alert"], r["labels"]["severity"]) for r in rules}
    assert found == {
        (LICENSE_EXPIRES, "warning"),
        (LICENSE_EXPIRES, "critical"),
        (CREDENTIAL_EXPIRES, "warning"),
        (CREDENTIAL_EXPIRES, "critical"),
        (LICENSE_NEARLY_FULL, "warning"),
        (LICENSE_OVERBOOKED, "critical"),
        (LICENSE_SOURCE_FAILS, "warning"),
        (CREDENTIAL_LOCKED, "critical"),
        (LICENSE_REPORT_STALE, "warning"),
        (LICENSE_POOL_MISMATCH, "warning"),
    }
    locked = next(r for r in rules if r["alert"] == CREDENTIAL_LOCKED)
    assert locked["expr"] == "portal_licenses_locked == 1"
    assert "$labels.responsible" in locked["annotations"]["hint"]
    assert "$labels.servers" in locked["annotations"]["hint"]
    assert all(r["annotations"]["url"] == "https://portal.example.test/licenses/" for r in rules)
    no_fail = RuleInputs(**{**base.__dict__, "licenses": True, "licenses_failures": 0})
    rules = {g["name"]: g["rules"] for g in rule_file(no_fail)["groups"]}["portal-lizenzen"]
    assert LICENSE_SOURCE_FAILS not in {r["alert"] for r in rules}
