"""Seit 3.70.2: Migration 110 entfernt die ungenutzte Tabelle notification_log."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

from infraportal.db import _MIGRATIONS, Database, _split_statements


def _tables(path: Path) -> set[str]:
    with closing(sqlite3.connect(path)) as conn:
        rows = conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    return {row[0] for row in rows}


def _counts(path: Path, tables: set[str]) -> dict[str, int]:
    with closing(sqlite3.connect(path)) as conn:
        return {t: conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in tables}  # noqa: S608


def test_migration_110_entfernt_nur_notification_log(tmp_path: Path) -> None:
    path = tmp_path / "portal.sqlite3"
    with closing(sqlite3.connect(path)) as conn, conn:
        for script in _MIGRATIONS[:109]:
            for statement in _split_statements(script):
                conn.execute(statement)
        conn.execute("PRAGMA user_version = 109")
        conn.execute(
            "INSERT INTO app_settings (key, value, updated_at, updated_by)"
            " VALUES ('PORTAL_RUNNING_VERSION', '3.70.1', '2026-12-01T00:00:00Z', 'System')"
        )
        conn.execute(
            "INSERT INTO notification_log (certificate_id, stage, channel, sent_at)"
            " VALUES (1, 30, 'mail', '2026-01-01')"
        )
    before = _tables(path)
    assert "notification_log" in before
    kept = before - {"notification_log", "sqlite_sequence"}
    counts = _counts(path, kept)

    Database(path).migrate()

    assert _tables(path) - {"sqlite_sequence"} >= kept
    assert "notification_log" not in _tables(path)
    assert _counts(path, kept) == counts
    assert counts["app_settings"] == 1
