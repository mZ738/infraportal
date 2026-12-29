"""Seit 3.70.2: Der Start sichert vor der ersten ausstehenden Migration.

Bis 3.70.1 migrierte der Start unter Docker ohne Sicherung; sie war ein Handschritt laut README.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from infraportal import audit, backup
from infraportal.backup import backup_before_migration, create_update_backup
from infraportal.db import _MIGRATIONS, Database, _split_statements, latest_schema_version
from infraportal.runtime_settings import resolve_settings

NOW = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)


def _old_database(path: Path, version: int = 136, running: str | None = None) -> Path:
    with closing(sqlite3.connect(path)) as conn, conn:
        for script in _MIGRATIONS[:version]:
            for statement in _split_statements(script):
                conn.execute(statement)
        conn.execute(f"PRAGMA user_version = {version}")
        if running:
            conn.execute(
                "INSERT INTO app_settings (key, value, updated_at, updated_by)"
                " VALUES ('PORTAL_RUNNING_VERSION', ?, '2026-12-01T00:00:00Z', 'System')",
                (running,),
            )
    return path


def _version(path: Path) -> int:
    with closing(sqlite3.connect(path)) as conn:
        return conn.execute("PRAGMA user_version").fetchone()[0]


def _update_backups(directory: Path) -> list[Path]:
    return sorted(directory.glob("portal-vor-update-*.sqlite3"))


def test_start_sichert_vor_der_migration(tmp_path: Path) -> None:
    """Ohne Korrektur liegt nach dem Start keine Sicherung vor, und das Schema ist neu."""
    path = _old_database(tmp_path / "portal.sqlite3", running="3.65.0")
    env = {"DATABASE_PATH": str(path), "BACKUP_DIR": str(tmp_path / "backup")}
    resolve_settings(env)
    [saved] = _update_backups(tmp_path / "backup")
    assert saved.name.startswith("portal-vor-update-3.65.0-")
    assert _version(saved) == 136
    assert _version(path) == latest_schema_version()
    database = Database(path)
    with database.connect() as conn:
        rows = conn.execute("SELECT action, target FROM audit_log").fetchall()
    assert ("Backup vor Migration", saved.name) in [tuple(row) for row in rows]


def test_ohne_bekannte_version_traegt_die_sicherung_das_schema(tmp_path: Path) -> None:
    path = _old_database(tmp_path / "portal.sqlite3")
    result = backup_before_migration(path, latest_schema_version(), env={}, now=NOW)
    assert result is not None
    assert result.path.parent == tmp_path / "backup"
    assert result.path.name.startswith("portal-vor-update-schema136-")


def test_neue_datenbank_und_aktuelles_schema_ohne_sicherung(tmp_path: Path) -> None:
    missing = tmp_path / "neu.sqlite3"
    assert backup_before_migration(missing, latest_schema_version(), env={}) is None
    current = tmp_path / "aktuell.sqlite3"
    Database(current).migrate()
    assert backup_before_migration(current, latest_schema_version(), env={}) is None
    assert not (tmp_path / "backup").exists()


def test_frische_sicherung_desselben_schemas_reicht(tmp_path: Path) -> None:
    """install.ps1 und das Docker-Update sichern vorher; eine zweite verdrängte sonst eine
    ältere Sicherung aus der Aufbewahrung von drei."""
    path = _old_database(tmp_path / "portal.sqlite3")
    directory = tmp_path / "backup"
    create_update_backup(path, directory, "3.65.0", now=NOW - timedelta(minutes=10))
    assert backup_before_migration(path, latest_schema_version(), env={}, now=NOW) is None
    assert len(_update_backups(directory)) == 1


def test_alte_oder_fremde_sicherung_reicht_nicht(tmp_path: Path) -> None:
    path = _old_database(tmp_path / "portal.sqlite3")
    directory = tmp_path / "backup"
    create_update_backup(path, directory, "3.64.1", now=NOW - timedelta(hours=2))
    other = _old_database(tmp_path / "anderes.sqlite3", version=135)
    create_update_backup(other, directory, "3.60.0", now=NOW - timedelta(minutes=5))
    result = backup_before_migration(path, latest_schema_version(), env={}, now=NOW)
    assert result is not None
    assert len(_update_backups(directory)) == 3


def test_gespeichertes_backup_dir_gilt_vor_der_umgebung(tmp_path: Path) -> None:
    path = _old_database(tmp_path / "portal.sqlite3")
    stored = tmp_path / "gespeichert"
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute(
            "INSERT INTO app_settings (key, value, updated_at, updated_by)"
            " VALUES ('BACKUP_DIR', ?, '2026-12-01T00:00:00Z', 'admin')",
            (str(stored),),
        )
    env = {"BACKUP_DIR": str(tmp_path / "umgebung")}
    result = backup_before_migration(path, latest_schema_version(), env=env, now=NOW)
    assert result is not None
    assert result.path.parent == stored


def test_scheitert_die_sicherung_wird_nicht_migriert(tmp_path: Path) -> None:
    path = _old_database(tmp_path / "portal.sqlite3")
    blocked = tmp_path / "backup"
    blocked.write_text("keine Ordner", encoding="utf-8")
    env = {"DATABASE_PATH": str(path), "BACKUP_DIR": str(blocked)}
    with pytest.raises(FileExistsError):
        resolve_settings(env)
    assert _version(path) == 136


def test_versionsschluessel_wie_im_aenderungsprotokoll() -> None:
    assert backup._RUNNING_VERSION_KEY == audit._VERSION_KEY


def _wal(path: Path) -> Path:
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("PRAGMA journal_mode = WAL").fetchone()[0] == "wal"
    return path


def _sidecars(directory: Path) -> list[str]:
    return sorted(p.name for p in directory.iterdir() if p.name.endswith(("-wal", "-shm")))


def test_sicherung_ist_eine_einzelne_datei(tmp_path: Path) -> None:
    """Bis 3.70.2 trug die Kopie den WAL-Modus der Datenbank, und die Prüfung beim Start legte
    -wal und -shm neben die Sicherung."""
    path = _wal(_old_database(tmp_path / "portal.sqlite3"))
    directory = tmp_path / "backup"
    saved = create_update_backup(path, directory, "3.70.1", now=NOW - timedelta(minutes=10)).path
    with closing(sqlite3.connect(saved)) as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
    assert backup_before_migration(path, latest_schema_version(), env={}, now=NOW) is None
    assert _sidecars(directory) == []


def test_alte_sicherung_im_wal_modus_wird_gelesen_ohne_anzulegen(tmp_path: Path) -> None:
    path = _old_database(tmp_path / "portal.sqlite3")
    directory = tmp_path / "backup"
    saved = create_update_backup(path, directory, "3.70.1", now=NOW - timedelta(minutes=10)).path
    _wal(saved)
    assert _sidecars(directory) == []
    assert backup_before_migration(path, latest_schema_version(), env={}, now=NOW) is None
    assert _sidecars(directory) == []


def test_aufbewahrung_entfernt_liegengebliebene_nebendateien(tmp_path: Path) -> None:
    path = _old_database(tmp_path / "portal.sqlite3")
    directory = tmp_path / "backup"
    oldest = create_update_backup(path, directory, "3.70.0", now=NOW - timedelta(days=3)).path
    for suffix in ("-wal", "-shm"):
        Path(f"{oldest}{suffix}").write_bytes(b"")
    for days in (2, 1, 0):
        create_update_backup(path, directory, "3.70.1", now=NOW - timedelta(days=days))
    assert not oldest.exists()
    assert _sidecars(directory) == []
