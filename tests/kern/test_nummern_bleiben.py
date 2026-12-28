"""Seit 3.65.0 (Migration 95): Nummern verlinkbarer Einträge werden nicht neu vergeben."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from infraportal import db
from infraportal.db import _MIGRATIONS, LINKED_TABLES, Database, _split_statements

STAMP = "2026-12-16T10:00:00Z"


def _schema_94(path: Path) -> None:
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("PRAGMA foreign_keys = ON")
        for script in _MIGRATIONS[:94]:
            for statement in _split_statements(script):
                conn.execute(statement)
        conn.execute("PRAGMA user_version = 94")


def _fill(path: Path) -> None:
    """Zwei Systeme, ein Firewall-Server am ersten, mit Regel (ON DELETE CASCADE)."""
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("PRAGMA foreign_keys = ON")
        for name in ("alpha", "beta"):
            conn.execute(
                "INSERT INTO systems (name, first_report_at, last_report_at) VALUES (?, ?, ?)",
                (name, STAMP, STAMP),
            )
        conn.execute(
            "INSERT INTO servers (name, system_id, created_at, updated_at) VALUES (?, 1, ?, ?)",
            ("fw-alpha", STAMP, STAMP),
        )
        conn.execute(
            "INSERT INTO server_addresses (server_id, position, ip_address)"
            " VALUES (1, 0, '10.0.0.1')"
        )
        conn.execute(
            "INSERT INTO firewall_rules (server_id, address_id, server_role, peer, protocol,"
            " ports, port_first, created_at, updated_at)"
            " VALUES (1, 1, 'source', '10.0.0.2', 'tcp', '443', 443, ?, ?)",
            (STAMP, STAMP),
        )


def _sorted_schema(path: Path, kind: str) -> list[tuple[str, str]]:
    """Nur die umgebauten Tabellen: spätere Migrationen legen eigene Indizes an."""
    with closing(sqlite3.connect(path)) as conn:
        return sorted(
            row
            for row in conn.execute(
                "SELECT name, tbl_name FROM sqlite_master WHERE type = ? AND sql IS NOT NULL",
                (kind,),
            )
            if row[1] in LINKED_TABLES
        )


def test_alle_verlinkbaren_tabellen_mit_autoincrement(tmp_path: Path) -> None:
    path = tmp_path / "portal.sqlite3"
    Database(path).migrate()
    with closing(sqlite3.connect(path)) as conn:
        for table in LINKED_TABLES:
            sql = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
            ).fetchone()[0]
            assert "AUTOINCREMENT" in sql, table
        assert not conn.execute(
            "SELECT name FROM sqlite_master WHERE name LIKE '%_autoincrement'"
        ).fetchall()


def test_bestand_bleibt_beim_umbau(tmp_path: Path) -> None:
    path = tmp_path / "portal.sqlite3"
    _schema_94(path)
    _fill(path)
    indexes = _sorted_schema(path, "index")
    database = Database(path)
    database.migrate()
    assert database.schema_version() == len(_MIGRATIONS)
    # Einen Index benennt Migration 138 um (Ticket-Nr. der Firewall-Regeln).
    renamed = {"idx_firewall_rules_tfs_number": "idx_firewall_rules_ticket_reference"}
    expected = sorted((renamed.get(name, name), table) for name, table in indexes)
    assert _sorted_schema(path, "index") == expected
    with database.transaction() as conn:
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        rows = conn.execute("SELECT id, name FROM systems ORDER BY id").fetchall()
        assert [tuple(row) for row in rows] == [
            (1, "alpha"),
            (2, "beta"),
        ]
        # DROP TABLE lief ohne Fremdschlüssel: Server und Regel sind noch da.
        assert conn.execute("SELECT system_id FROM servers").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM firewall_rules").fetchone()[0] == 1
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()


def test_geloeschte_nummer_kommt_nicht_wieder(tmp_path: Path) -> None:
    path = tmp_path / "portal.sqlite3"
    _schema_94(path)
    _fill(path)
    database = Database(path)
    database.migrate()
    with database.transaction() as conn:
        conn.execute("DELETE FROM systems WHERE id = 2")
        cursor = conn.execute(
            "INSERT INTO systems (name, first_report_at, last_report_at) VALUES ('gamma', ?, ?)",
            (STAMP, STAMP),
        )
        assert cursor.lastrowid == 3
        # Fremdschlüssel wirken wieder: Server weg, Regel weg.
        conn.execute("DELETE FROM servers WHERE id = 1")
        assert conn.execute("SELECT COUNT(*) FROM firewall_rules").fetchone()[0] == 0


def test_neuer_fremdschluesselfehler_bricht_ab(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "portal.sqlite3"
    _schema_94(path)
    _fill(path)

    def broken(conn: sqlite3.Connection) -> None:
        conn.execute("UPDATE servers SET system_id = 99")

    monkeypatch.setitem(db._STEPS, 95, broken)
    with pytest.raises(RuntimeError, match="Fremdschlüssel"):
        Database(path).migrate()
    database = Database(path)
    assert database.schema_version() == 94
    with database.connect() as conn:
        assert conn.execute("SELECT system_id FROM servers").fetchone()[0] == 1
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1


def test_alter_fremdschluesselfehler_blockiert_nicht(tmp_path: Path) -> None:
    path = tmp_path / "portal.sqlite3"
    _schema_94(path)
    _fill(path)
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("UPDATE servers SET system_id = 99")  # ohne PRAGMA: Schlüssel aus
    Database(path).migrate()
    assert Database(path).schema_version() == len(_MIGRATIONS)
