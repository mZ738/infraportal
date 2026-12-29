"""Ein Update geht direkt ab 4.14; ältere Stände bleiben unverändert und bekommen eine Meldung."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from infraportal.__main__ import main
from infraportal.db import (
    _MIGRATIONS,
    MIN_UPDATE_SCHEMA,
    UpdateBaseError,
    _split_statements,
    check_update_base,
    latest_schema_version,
)
from infraportal.runtime_settings import resolve_settings

ROOT = Path(__file__).resolve().parents[2]


def _database(path: Path, version: int) -> Path:
    with closing(sqlite3.connect(path)) as conn, conn:
        for script in _MIGRATIONS[:version]:
            for statement in _split_statements(script):
                conn.execute(statement)
        conn.execute(f"PRAGMA user_version = {version}")
    return path


def _version(path: Path) -> int:
    with closing(sqlite3.connect(path)) as conn:
        return conn.execute("PRAGMA user_version").fetchone()[0]


def test_an_older_database_is_refused_and_left_alone(tmp_path: Path) -> None:
    path = _database(tmp_path / "portal.sqlite3", MIN_UPDATE_SCHEMA - 1)
    before = path.read_bytes()
    env = {"DATABASE_PATH": str(path), "BACKUP_DIR": str(tmp_path / "backup")}
    with pytest.raises(UpdateBaseError, match=r"zuerst auf Version 5\.0\.0 aktualisieren"):
        resolve_settings(env)
    assert path.read_bytes() == before
    assert not (tmp_path / "backup").exists()


def test_the_command_names_the_reason_without_a_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _database(tmp_path / "portal.sqlite3", MIN_UPDATE_SCHEMA - 1)
    monkeypatch.setenv("DATABASE_PATH", str(path))
    assert main(["check"]) == 2
    assert "für ein direktes Update zu alt" in capsys.readouterr().err


def test_the_oldest_supported_database_is_updated(tmp_path: Path) -> None:
    path = _database(tmp_path / "portal.sqlite3", MIN_UPDATE_SCHEMA)
    env = {"DATABASE_PATH": str(path), "BACKUP_DIR": str(tmp_path / "backup")}
    _settings, problem = resolve_settings(env)
    assert problem is None
    assert _version(path) == latest_schema_version()


def test_new_and_empty_databases_pass(tmp_path: Path) -> None:
    missing = tmp_path / "neu.sqlite3"
    check_update_base(missing)
    assert not missing.exists()
    empty = tmp_path / "leer.sqlite3"
    empty.touch()
    check_update_base(empty)


def test_the_installer_refuses_older_versions_before_any_change() -> None:
    script = (ROOT / "deploy/windows-iis/install.ps1").read_text(encoding="utf-8-sig")
    gate = script.index('$minimumVersion = [version]"4.14.0"')
    assert gate < script.index("Direkt aktualisieren lässt sich ab $minimumVersion")
    assert script.index("Direkt aktualisieren lässt sich") < script.index("Stop-ScheduledTask")
    assert script.index("Direkt aktualisieren lässt sich") < script.index(
        "Install-WindowsFeature -"
    )
