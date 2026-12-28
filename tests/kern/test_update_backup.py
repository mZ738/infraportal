"""Sicherung vor einem Update und Versionswechsel im Änderungsprotokoll (seit 1.17.0)."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from infraportal import __version__, auditchain
from infraportal.__main__ import main
from infraportal.audit import AuditLog, note_version
from infraportal.backup import create_backup, create_update_backup
from infraportal.db import _MIGRATIONS, Database, _split_statements, to_db_timestamp
from infraportal.repository import Repository

from ..conftest import TEST_PASSWORD

START = datetime(2026, 11, 1, tzinfo=UTC)


@pytest.fixture
def database(tmp_path: Path) -> Database:
    db = Database(tmp_path / "portal.sqlite3")
    db.migrate()
    return db


def actions(database: Database) -> list[tuple[str, str, str]]:
    return [(e.actor, e.action, e.target) for e in AuditLog(database).entries()]


# --- Sicherung vor dem Update ----------------------------------------------------------------


def test_update_backup_keeps_three_and_leaves_regular_ones(
    database: Database, tmp_path: Path
) -> None:
    source, target = database.path, tmp_path / "backup"
    create_backup(source, target, keep=14, now=START)
    for day in range(5):
        create_update_backup(source, target, f"1.1{day}.0", now=START + timedelta(days=day))
    names = sorted(path.name for path in target.iterdir())
    assert names == [
        "portal-20261101-000000.sqlite3",
        "portal-vor-update-1.12.0-20261103-000000.sqlite3",
        "portal-vor-update-1.13.0-20261104-000000.sqlite3",
        "portal-vor-update-1.14.0-20261105-000000.sqlite3",
    ]
    # Die regelmäßige Aufbewahrung zählt die Sicherungen vor einem Update nicht mit.
    create_backup(source, target, keep=1, now=START + timedelta(days=9))
    assert len([p for p in target.iterdir() if "vor-update" in p.name]) == 3


def test_update_backup_does_not_touch_the_schema(tmp_path: Path) -> None:
    """Wie eine Datenbank einer älteren Version: Schema und Inhalt bleiben, wie sie sind."""
    old = tmp_path / "alt.sqlite3"
    with closing(sqlite3.connect(old)) as conn, conn:
        conn.execute("CREATE TABLE users (id INTEGER PRIMARY KEY)")
        conn.execute("PRAGMA user_version = 3")
    result = create_update_backup(old, tmp_path / "backup", "0.9.0")
    for path in (old, result.path):
        with closing(sqlite3.connect(path)) as conn:
            assert conn.execute("PRAGMA user_version").fetchone()[0] == 3


def test_odd_version_text_is_safe_in_the_name(database: Database, tmp_path: Path) -> None:
    result = create_update_backup(database.path, tmp_path / "b", "../1.0 beta", now=START)
    assert result.path.parent == tmp_path / "b"
    assert result.path.name == "portal-vor-update-.._1.0_beta-20261101-000000.sqlite3"


def test_cli_backup_before_update(
    database: Database,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("DATABASE_PATH", str(database.path))
    monkeypatch.setenv("BACKUP_DIR", str(tmp_path / "backup"))
    assert main(["backup", "--before-update", "1.16.0"]) == 0
    assert "Backup vor dem Update geprüft und geschrieben" in capsys.readouterr().out
    [backup] = (tmp_path / "backup").iterdir()
    assert backup.name.startswith("portal-vor-update-1.16.0-")
    actor, action, target = actions(database)[0]
    assert (actor, action) == ("System", "Backup vor Update")
    assert target == f"1.16.0: {backup.name}"
    # Der erste Start danach nennt beide Versionen.
    assert note_version(database, "1.17.0") == "Update 1.16.0 → 1.17.0"


def test_cli_backup_before_update_without_backup_dir(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_PATH", str(database.path))
    monkeypatch.delenv("BACKUP_DIR", raising=False)
    assert main(["backup", "--before-update", "1.16.0"]) == 0
    assert len(list((database.path.parent / "backup").iterdir())) == 1


def test_cli_backup_before_update_does_not_migrate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = tmp_path / "alt.sqlite3"
    with closing(sqlite3.connect(old)) as conn, conn:
        conn.execute("CREATE TABLE users (id INTEGER PRIMARY KEY)")
        conn.execute("PRAGMA user_version = 3")
    monkeypatch.setenv("DATABASE_PATH", str(old))
    monkeypatch.setenv("BACKUP_DIR", str(tmp_path / "backup"))
    # Ohne Tabellen für Protokoll und Version: Die Sicherung gelingt trotzdem.
    assert main(["backup", "--before-update", "0.9.0"]) == 0
    with closing(sqlite3.connect(old)) as conn, conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 3


def test_cli_backup_before_update_from_schema_without_hash_chain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Seit 3.70.1: Update von 3.65.0 (Schema 96, vor der Hash-Kette aus Migration 100).

    Bis 3.70.0 scheiterte der Eintrag mit OperationalError, und install.ps1 zeigte diese
    Warnung als Pfad der Sicherung an.
    """
    old = tmp_path / "alt.sqlite3"
    with closing(sqlite3.connect(old)) as conn, conn:
        for script in _MIGRATIONS[:96]:
            for statement in _split_statements(script):
                conn.execute(statement)
        conn.execute("PRAGMA user_version = 96")
    monkeypatch.setenv("DATABASE_PATH", str(old))
    monkeypatch.setenv("BACKUP_DIR", str(tmp_path / "backup"))
    assert main(["backup", "--before-update", "3.65.0"]) == 0
    captured = capsys.readouterr()
    assert "nicht" not in captured.err
    [line] = [x for x in captured.out.splitlines() if "geschrieben: " in x]
    assert line.startswith("Backup vor dem Update geprüft und geschrieben: ")
    with closing(sqlite3.connect(old)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 96
        assert conn.execute("SELECT actor, action FROM audit_log").fetchall() == [
            ("System", "Backup vor Update")
        ]
    # Der erste Start mit dem neuen Schema hängt den Eintrag an die Kette.
    database = Database(old)
    database.migrate()
    with database.connect() as conn:
        verdict = auditchain.verify(conn)
    assert verdict.ok
    assert verdict.pending == 0
    assert ("System", "Backup vor Update") in [(a, b) for a, b, _ in actions(database)]


def test_cli_backup_before_first_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "fehlt.sqlite3"))
    assert main(["backup", "--before-update", "1.16.0"]) == 0
    assert "nichts zu sichern" in capsys.readouterr().out
    assert not (tmp_path / "fehlt.sqlite3").exists()


# --- Versionswechsel im Änderungsprotokoll ---------------------------------------------------


def test_new_installation_is_noted_once(database: Database) -> None:
    assert note_version(database, "1.17.0") == "Installation 1.17.0"
    assert note_version(database, "1.17.0") is None
    assert actions(database) == [("System", "Installation", "1.17.0")]


def test_update_and_downgrade_are_noted(database: Database) -> None:
    note_version(database, "1.17.0")
    assert note_version(database, "1.17.1") == "Update 1.17.0 → 1.17.1"
    assert note_version(database, "1.9.0") == "Wechsel auf ältere Version 1.17.1 → 1.9.0"


def test_first_start_of_an_existing_portal(database: Database) -> None:
    Repository(database).create_user("admin", TEST_PASSWORD)
    assert note_version(database, "1.17.0") == "Update auf 1.17.0"


def test_version_note_never_prunes_the_log(database: Database) -> None:
    """Die eingestellte Aufbewahrung kennt nur das laufende Portal; hier wird nichts gelöscht."""
    old = to_db_timestamp(datetime.now(UTC) - timedelta(days=800))
    with database.transaction() as conn:
        conn.execute(
            "INSERT INTO audit_log (at, actor, ip, action, target, outcome)"
            " VALUES (?, 'admin', '', 'Alt', '', 'ok')",
            (old,),
        )
    note_version(database, "1.17.0")
    assert ("admin", "Alt", "") in actions(database)


def test_version_key_is_not_a_setting(database: Database) -> None:
    from infraportal.runtime_settings import SettingsStore

    note_version(database, "1.17.0")
    assert SettingsStore(database).values() == {}


def test_running_version_is_the_package_version() -> None:
    assert __version__.count(".") == 2


def test_installer_backs_up_before_copying() -> None:
    installer = (
        Path(__file__).parent.parent.parent / "deploy" / "windows-iis" / "install.ps1"
    ).read_text(encoding="utf-8-sig")
    backup = installer.index('"--before-update"')
    assert installer.index("Stop-ScheduledTask -TaskName $TaskName") < backup
    assert backup < installer.index("& robocopy.exe")
    assert "[switch] $SkipBackup" in installer


def test_installer_reads_only_its_own_success_line() -> None:
    """Seit 3.70.1: Eine Warnung mit „nicht geschrieben: …“ ist nicht der Pfad der Sicherung."""
    installer = (
        Path(__file__).parent.parent.parent / "deploy" / "windows-iis" / "install.ps1"
    ).read_text(encoding="utf-8-sig")
    assert "-match '^Backup vor dem Update geprüft und geschrieben: '" in installer
    assert "-match 'geschrieben: '" not in installer


def test_installer_names_env_copy_in_utc_like_the_database_backup() -> None:
    installer = (
        Path(__file__).parent.parent.parent / "deploy" / "windows-iis" / "install.ps1"
    ).read_text(encoding="utf-8-sig")
    assert '(Get-Date).ToUniversalTime().ToString("yyyyMMdd-HHmmss")' in installer
    assert 'Get-Date -Format "yyyyMMdd-HHmmss"' not in installer
