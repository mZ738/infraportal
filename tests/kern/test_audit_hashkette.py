"""Seit 3.67.0: Hash-Kette und Trigger des Änderungsprotokolls (auditchain.py)."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal import auditchain
from infraportal.audit import AuditLog
from infraportal.config import load_settings
from infraportal.db import Database, to_db_timestamp
from infraportal.web import create_app

from ..conftest import TEST_PASSWORD, base_env, login, undo_ticket_reference


@pytest.fixture
def database(tmp_path: Path) -> Database:
    db = Database(tmp_path / "portal.sqlite3")
    db.migrate()
    return db


def _raw(database: Database) -> sqlite3.Connection:
    """Verbindung an der Anwendung vorbei, wie ein Werkzeug auf der Datei."""
    return sqlite3.connect(database.path, isolation_level=None)


def test_entries_form_a_chain_that_verifies(database: Database) -> None:
    log = AuditLog(database)
    for number in range(5):
        log.record("anna", "192.0.2.1", "Aktion", target=f"Ziel {number}")
    verdict = log.verify()
    assert verdict.ok
    assert verdict.checked == 5
    with database.connect() as conn:
        rows = conn.execute("SELECT hash FROM audit_log ORDER BY id").fetchall()
    assert all(len(row[0]) == 64 for row in rows)
    assert len({row[0] for row in rows}) == 5


def test_triggers_block_update_and_delete(database: Database) -> None:
    AuditLog(database).record("anna", "", "Aktion", target="Ziel")
    conn = _raw(database)
    with pytest.raises(sqlite3.DatabaseError, match="nicht ändern"):
        conn.execute("UPDATE audit_log SET target = 'anders'")
    with pytest.raises(sqlite3.DatabaseError, match="nicht ändern"):
        conn.execute("UPDATE audit_log SET hash = NULL")
    with pytest.raises(sqlite3.DatabaseError, match="Aufbewahrung"):
        conn.execute("DELETE FROM audit_log")
    with pytest.raises(sqlite3.DatabaseError, match="Anker"):
        conn.execute("DELETE FROM audit_chain")
    conn.close()
    assert AuditLog(database).verify().ok


def test_tampering_past_the_triggers_breaks_the_chain(database: Database) -> None:
    log = AuditLog(database)
    for number in range(4):
        log.record("anna", "", "Aktion", target=f"Ziel {number}")
    conn = _raw(database)
    conn.execute("DROP TRIGGER audit_log_unveraenderlich")
    conn.execute("UPDATE audit_log SET target = 'geschönt' WHERE id = 3")
    conn.close()
    verdict = log.verify()
    assert not verdict.ok
    assert verdict.broken_id == 3
    assert verdict.checked == 2
    assert verdict.reason == "Hash passt nicht"


def test_a_deleted_entry_shows_as_a_break(database: Database) -> None:
    log = AuditLog(database)
    for number in range(4):
        log.record("anna", "", "Aktion", target=f"Ziel {number}")
    conn = _raw(database)
    conn.execute("DROP TRIGGER audit_log_nicht_loeschen")
    conn.execute("DELETE FROM audit_log WHERE id = 2")
    conn.close()
    verdict = log.verify()
    assert (verdict.ok, verdict.broken_id) == (False, 3)


def test_rows_written_in_sql_are_sealed_on_the_next_write(database: Database) -> None:
    """Wie eine Migration, die einen Eintrag in SQL schreibt (etwa 28 und 53)."""
    log = AuditLog(database)
    log.record("anna", "", "Vorher")
    with database.transaction() as conn:
        conn.execute(
            "INSERT INTO audit_log (at, actor, ip, action, target, outcome)"
            " VALUES ('2026-12-17T08:00:00Z', 'System', '', 'Aus SQL', '', 'ok')"
        )
    pending = log.verify()
    assert (pending.ok, pending.checked, pending.pending) == (True, 1, 1)
    log.record("anna", "", "Nachher")
    assert (log.verify().checked, log.verify().pending) == (3, 0)
    # Auch ein Neustart versiegelt.
    with database.transaction() as conn:
        conn.execute(
            "INSERT INTO audit_log (at, actor, ip, action, target, outcome)"
            " VALUES ('2026-12-17T09:00:00Z', 'System', '', 'Aus SQL 2', '', 'ok')"
        )
    database.migrate()
    assert log.verify().checked == 4


def test_retention_removes_from_the_front_and_keeps_an_anchor(database: Database) -> None:
    old = to_db_timestamp(datetime.now(UTC) - timedelta(days=400))
    with database.transaction() as conn:
        for number in range(3):
            conn.execute(
                "INSERT INTO audit_log (at, actor, ip, action, target, outcome)"
                " VALUES (?, 'alt', '', 'Alt', ?, 'ok')",
                (old, str(number)),
            )
        auditchain.seal(conn)
    log = AuditLog(database, retention_days=365)
    log.record("anna", "", "Neu")
    with database.connect() as conn:
        assert [r[0] for r in conn.execute("SELECT action FROM audit_log")] == ["Neu"]
        anchor = conn.execute("SELECT anchor_id, pruning FROM audit_chain").fetchone()
    assert tuple(anchor) == (3, 0)
    verdict = log.verify()
    assert (verdict.ok, verdict.checked, verdict.anchor_id) == (True, 1, 3)


def test_migration_seals_an_existing_log(tmp_path: Path) -> None:
    """Bestand aus der Zeit vor 3.67.0 bekommt beim Update seine Hashes."""
    database = Database(tmp_path / "alt.sqlite3")
    database.migrate()
    with database.transaction() as conn:
        for number in range(3):
            conn.execute(
                "INSERT INTO audit_log (at, actor, ip, action, target, outcome)"
                " VALUES ('2026-12-01T08:00:00Z', 'anna', '', 'Alt', ?, 'ok')",
                (str(number),),
            )
    conn = _raw(database)
    for name in (
        "audit_log_unveraenderlich",
        "audit_log_nicht_loeschen",
        "audit_chain_kein_loeschen",
    ):
        conn.execute(f"DROP TRIGGER {name}")
    conn.execute("UPDATE audit_log SET hash = NULL")
    conn.execute("DROP TABLE audit_chain")
    conn.execute("ALTER TABLE audit_log DROP COLUMN hash")
    # Spätere Migrationen ebenfalls zurück, damit sie beim erneuten Lauf nicht scheitern.
    conn.execute("DROP TABLE IF EXISTS sap_disk_samples")  # 101
    conn.execute("ALTER TABLE certificates DROP COLUMN renewal")  # 102
    conn.execute("DROP TABLE IF EXISTS calendar_feeds")  # 103
    conn.execute("DROP TABLE IF EXISTS certificate_requests")  # 104
    conn.execute("DROP TABLE IF EXISTS firewall_rule_checks")  # 105
    conn.execute("DROP TABLE IF EXISTS report_subscriptions")  # 106
    for column in ("required_all", "required_teams", "required_products"):  # 107
        conn.execute(f"ALTER TABLE software_products DROP COLUMN {column}")
    conn.execute("DROP TABLE IF EXISTS ad_target_requests")  # 108
    conn.execute("DROP TABLE IF EXISTS ad_target_templates")  # 108
    conn.execute("ALTER TABLE tasks DROP COLUMN blocked_ticket")  # 109
    conn.execute("ALTER TABLE sap_package_items DROP COLUMN system")  # 117
    conn.execute("ALTER TABLE ticket_imports DROP COLUMN fields")  # 117
    for column in ("expires_on", "reminded"):  # 116
        conn.execute(f"ALTER TABLE user_devops_tokens DROP COLUMN {column}")
    conn.execute("ALTER TABLE maintenance_plan_silences DROP COLUMN target")  # 121
    for column in ("scope", "scope_team"):  # 121
        conn.execute(f"ALTER TABLE maintenance DROP COLUMN {column}")
    conn.execute("ALTER TABLE users DROP COLUMN start_page")  # 122
    conn.execute("DROP TABLE task_user_options")  # 125, 126
    conn.execute("ALTER TABLE task_notify_prefs DROP COLUMN tickets")  # 127
    for column in ("home_style", "accent", "motion"):  # 131
        conn.execute(f"ALTER TABLE users DROP COLUMN {column}")
    undo_ticket_reference(conn)  # 138
    conn.execute("PRAGMA user_version = 99")
    conn.close()
    database.migrate()
    assert database.schema_version() >= 100
    verdict = AuditLog(database).verify()
    assert (verdict.ok, verdict.checked) == (True, 3)
    with database.connect() as conn:
        triggers = {
            r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'")
        }
    assert {"audit_log_unveraenderlich", "audit_log_nicht_loeschen"} <= triggers


def test_admin_page_checks_the_chain(tmp_path: Path) -> None:
    settings = load_settings(base_env(tmp_path))
    with TestClient(create_app(settings, start_scheduler=False)) as client:
        assert login(client, "admin", TEST_PASSWORD).status_code == 303
        page = client.get("/admin/audit").text
        assert "Kette prüfen" in page
        assert "Kette intakt" not in page
        page = client.get("/admin/audit?kette=1").text
        assert "Kette intakt:" in page
        conn = sqlite3.connect(settings.database_path, isolation_level=None)
        conn.execute("DROP TRIGGER audit_log_unveraenderlich")
        conn.execute("UPDATE audit_log SET actor = 'jemand' WHERE id = 1")
        conn.close()
        page = client.get("/admin/audit?kette=1").text
        assert "Kette unterbrochen" in page
        assert "bei Eintrag 1" in page
