"""Seit 3.42.0: Sperre der AD-Konten (nach zu vielen falschen Kennwörtern).

Zugänge werden auch auf Sperrung geprüft, etwa nach mehrfach falschem Passwort: kritischer Alarm,
eigene Prüfung alle 5 Minuten. Quellen in
docs/lizenzen.md (msDS-User-Account-Control-Computed, lockoutTime).
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import UTC, timedelta
from pathlib import Path

import pytest

from infraportal.db import _MIGRATIONS, Database, _split_statements
from infraportal.licenses.ad import UF_LOCKOUT
from infraportal.licenses.config import LicenseSettings, load_license_settings
from infraportal.licenses.evaluate import evaluate
from infraportal.licenses.metrics import license_families
from infraportal.licenses.models import FETCH_LOCKOUT
from infraportal.licenses.repository import LicenseRepository
from infraportal.licenses.sync import LicenseSync

from .fake import DOMAIN, NOW, FakeDirectory, account, days

SETTINGS = LicenseSettings(ad_ous=((DOMAIN, ("Dienste", "Konten")),))
MINUTE = 600_000_000  # 100-ns-Intervalle
KEY = DOMAIN + chr(92) + "svc_a"  # Domäne\Anmeldename, Backslash per chr()


@pytest.fixture
def database(tmp_path: Path) -> Database:
    database = Database(tmp_path / "portal.sqlite3")
    database.migrate()
    return database


def ready(database: Database, directory: FakeDirectory, settings=SETTINGS) -> LicenseSync:
    """Abruf gelaufen: Die Konten sind als Zugänge bekannt."""
    sync = LicenseSync(database, settings, timezone=UTC, searchers=directory.open)
    assert sync.run(NOW)[0]
    return sync


def states(database: Database) -> dict[str, tuple[bool, object]]:
    return {c.name: (c.locked, c.locked_since) for c in LicenseRepository(database).credentials()}


def test_setting_default_five_minutes_and_zero_is_off(database: Database) -> None:
    assert load_license_settings({}).lockout_minutes == 5
    assert load_license_settings({"LICENSES_LOCKOUT_MINUTES": "0"}).lockout_minutes == 0
    directory = FakeDirectory()
    directory.add(account("svc_a", password_expires=days(90)))
    sync = ready(
        database, directory, LicenseSettings(**{**SETTINGS.__dict__, "lockout_minutes": 0})
    )
    assert not sync.lock_due(NOW)
    on = ready(database, directory)
    assert on.lock_due(NOW)
    assert on.check_locks(NOW)[0]
    assert not on.lock_due(NOW + timedelta(minutes=4))
    assert on.lock_due(NOW + timedelta(minutes=5))


def test_locked_by_the_computed_bit(database: Database) -> None:
    directory = FakeDirectory()
    locked = directory.add(account("svc_a", password_expires=days(90)))
    directory.add(account("svc_b", password_expires=days(90)))
    directory.lock(locked, computed=UF_LOCKOUT | 0x200, lockout_time=NOW - timedelta(minutes=3))
    sync = ready(database, directory)
    ok, message = sync.check_locks(NOW)
    assert ok, message
    assert "2 Konten geprüft, 1 gesperrt, 1 neu gesperrt" in message
    found = states(database)
    assert found["svc_a"][0] is True
    assert found["svc_a"][1].replace(microsecond=0) == (NOW - timedelta(minutes=3)).replace(
        microsecond=0
    )
    assert found["svc_b"] == (False, None)
    # Eine Suche für beide Konten (ODER über sAMAccountName), nicht je Konto.
    lock_searches = [c for c in directory.calls if "(|(sAMAccountName=" in c[1]]
    assert len(lock_searches) == 1
    # Entsperrt: der nächste Lauf meldet es und löscht „seit“.
    directory.lock(locked, computed=0x200, lockout_time=None)
    ok, message = sync.check_locks(NOW + timedelta(minutes=5))
    assert "1 entsperrt" in message
    assert states(database)["svc_a"] == (False, None)


def test_computed_missing_on_subtree_is_read_per_account(database: Database) -> None:
    directory = FakeDirectory()
    dn = directory.add(account("svc_a", password_expires=days(90), computed_on_subtree=False))
    directory.lock(dn, computed=UF_LOCKOUT, lockout_time=NOW - timedelta(minutes=1))
    sync = ready(database, directory)
    ok, message = sync.check_locks(NOW)
    assert ok
    assert "1 Konten einzeln nachgelesen" in message
    assert states(database)["svc_a"][0] is True


@pytest.mark.parametrize(
    ("duration", "minutes_ago", "locked"),
    [
        (-30 * MINUTE, 10, True),  # Sperrdauer 30 min, vor 10 min gesperrt
        (-30 * MINUTE, 45, False),  # abgelaufen, lockoutTime steht noch
        (-0x8000000000000000, 600, True),  # Annahme: bis ein Admin entsperrt
    ],
    ids=["noch-gesperrt", "abgelaufen", "bis-admin"],
)
def test_fallback_from_lockout_time_and_duration(
    database: Database, duration: int, minutes_ago: int, locked: bool
) -> None:
    directory = FakeDirectory()
    dn = directory.add(account("svc_a", password_expires=days(90)))
    directory.base_hidden.add(dn.lower())
    directory.lock(dn, lockout_time=NOW - timedelta(minutes=minutes_ago))
    directory.lockout_duration(duration)
    sync = ready(database, directory)
    ok, message = sync.check_locks(NOW)
    assert ok
    assert "1 aus lockoutTime und Sperrdauer berechnet" in message
    assert states(database)["svc_a"][0] is locked


def test_disabled_and_missing_accounts_are_not_checked(database: Database) -> None:
    directory = FakeDirectory()
    disabled = directory.add(account("svc_aus", password_expires=days(90), uac=0x202))
    directory.lock(disabled, computed=UF_LOCKOUT, lockout_time=NOW)
    directory.add(account("svc_an", password_expires=days(90)))
    sync = ready(database, directory)
    ok, message = sync.check_locks(NOW)
    assert ok
    assert "1 Konten geprüft" in message
    assert states(database)["svc_aus"] == (False, None)


def test_failure_counts_and_recovery_is_recorded_once(database: Database) -> None:
    directory = FakeDirectory()
    directory.add(account("svc_a", password_expires=days(90)))
    sync = ready(database, directory)
    repository = LicenseRepository(database)
    assert sync.check_locks(NOW)[0]
    assert FETCH_LOCKOUT not in {f.source for f in repository.fetches()}
    directory.fail = True
    for step in range(3):
        ok, _ = sync.check_locks(NOW + timedelta(minutes=5 * (step + 1)))
        assert not ok
    assert repository.failures_in_a_row()[FETCH_LOCKOUT] == 3
    # Der Abruf alle paar Stunden wird von den Prüfläufen nicht verschoben.
    assert repository.last_fetch() == NOW
    directory.fail = False
    assert sync.check_locks(NOW + timedelta(minutes=30))[0]
    assert repository.failures_in_a_row()[FETCH_LOCKOUT] == 0
    assert sync.check_locks(NOW + timedelta(minutes=35))[0]
    lock_rows = [f for f in repository.fetches() if f.source == FETCH_LOCKOUT]
    assert [f.ok for f in lock_rows] == [True, False, False, False]


def test_metric_only_for_locked_accounts(database: Database) -> None:
    directory = FakeDirectory()
    dn = directory.add(account("svc_a", password_expires=days(90)))
    directory.add(account("svc_b", password_expires=days(90)))
    directory.lock(dn, computed=UF_LOCKOUT, lockout_time=NOW)
    sync = ready(database, directory)
    assert sync.check_locks(NOW)[0]
    repository = LicenseRepository(database)
    result = evaluate(repository, SETTINGS, NOW.date())
    assert [item.name for item in result.locked_credentials] == ["svc_a"]
    families = {family.name: family for family in license_families(result)}
    text = families["portal_licenses_locked"].render()
    assert 'name="svc_a"' in text
    assert "svc_b" not in text
    assert families["portal_licenses_locked_accounts"].render().strip().endswith(" 1")


def test_migration_58_keeps_credentials_and_starts_unlocked(tmp_path: Path) -> None:
    path = tmp_path / "portal.sqlite3"
    stamp = "2026-12-01T00:00:00Z"
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("PRAGMA foreign_keys = ON")
        for script in _MIGRATIONS[:57]:
            for statement in _split_statements(script):
                conn.execute(statement)
        conn.execute("PRAGMA user_version = 57")
        conn.execute(
            "INSERT INTO credentials (name, kind, source, source_key, created_at, updated_at)"
            " VALUES ('svc_a', 'service', 'ad', ?, ?, ?), ('Token', 'token', 'manual', '', ?, ?)",
            (KEY, stamp, stamp, stamp, stamp),
        )
    database = Database(path)
    database.migrate()
    assert database.schema_version() == len(_MIGRATIONS) >= 58
    repository = LicenseRepository(database)
    found = {c.name: c for c in repository.credentials()}
    assert set(found) == {"svc_a", "Token"}
    assert not found["svc_a"].locked
    assert found["svc_a"].locked_since is None
    assert found["svc_a"].lock_checked_at is None
    assert repository.lock_targets() == [(found["svc_a"].id, KEY)]
