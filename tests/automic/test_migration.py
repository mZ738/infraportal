"""Seit 3.40.0: Migration 55 legt die Tabellen der Anwendung „Automic“ an, ohne Daten zu
verändern."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

from infraportal.automic.agents import AgentServer, ServerIndex
from infraportal.automic.client import parse_run
from infraportal.automic.config import load_automic_settings
from infraportal.automic.repository import AutomicRepository
from infraportal.db import _MIGRATIONS, Database, _split_statements
from infraportal.runtime_settings import SettingsStore

from ..conftest import undo_ticket_reference
from .fake import NOW, row


def test_migration_55_from_a_database_with_data(tmp_path: Path) -> None:
    path = tmp_path / "portal.sqlite3"
    stamp = "2026-12-01T00:00:00Z"
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("PRAGMA foreign_keys = ON")
        for script in _MIGRATIONS[:54]:
            for statement in _split_statements(script):
                conn.execute(statement)
        conn.execute("PRAGMA user_version = 54")
        for number in range(3):
            conn.execute(
                "INSERT INTO audit_log (at, actor, ip, action, target, outcome)"
                " VALUES (?, 'admin', '', 'Test', ?, 'ok')",
                (stamp, f"Ziel {number}"),
            )
        conn.execute(
            "INSERT INTO job_runs (job, finished_at, ok, summary) VALUES ('backup', ?, 1, 'ok')",
            (stamp,),
        )
        audit_before = conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0]

    database = Database(path)
    database.migrate()
    assert database.schema_version() == len(_MIGRATIONS) >= 55
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0] == audit_before
        assert conn.execute("SELECT COUNT(*) FROM job_runs").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM automic_runs").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM automic_fetches").fetchone()[0] == 0

    repository = AutomicRepository(database)
    assert repository.store([parse_run(row(1)), parse_run(row(1, status=1800))], now=NOW) == 2
    assert repository.count() == 1
    assert repository.runs_since(NOW.replace(hour=0))[0].status == 1800


# --- Seit 5.0.0: Migration 137 erhält die Regel „Agent und Server“ im Bestand -----------------

_RULE_KEYS = ("AUTOMIC_AGENT_PARTS", "AUTOMIC_AGENT_SEPARATOR")
_TAKEN_OVER = "Einstellung übernehmen"


def _back_to_136(path: Path) -> None:
    with closing(sqlite3.connect(path)) as conn, conn:
        undo_ticket_reference(conn)  # 138
        conn.execute("PRAGMA user_version = 136")


def _rule(path: Path) -> dict[str, str]:
    stored = SettingsStore(Database(path)).values()
    return {key: stored[key] for key in _RULE_KEYS if key in stored}


def _taken_over(path: Path) -> list[tuple[str, str]]:
    with closing(sqlite3.connect(path)) as conn:
        return conn.execute(
            "SELECT actor, target FROM audit_log WHERE action = ?", (_TAKEN_OVER,)
        ).fetchall()


def test_migration_137_sets_nothing_on_a_fresh_installation(tmp_path: Path) -> None:
    path = tmp_path / "portal.sqlite3"
    database = Database(path)
    database.migrate()
    assert database.schema_version() == len(_MIGRATIONS) >= 137
    assert _rule(path) == {}
    assert _taken_over(path) == []
    settings = load_automic_settings(SettingsStore(database).values())
    assert (settings.agent_separator, settings.agent_parts) == ("_", 0)


def test_migration_137_sets_nothing_without_automic(tmp_path: Path) -> None:
    """Bestand, der Automic nie benutzt hat: Dort gab es keine Zuordnung, die bleiben müsste."""
    path = tmp_path / "portal.sqlite3"
    database = Database(path)
    database.migrate()
    SettingsStore(database).replace({"PORTAL_TITLE": "Testportal"}, "admin")
    _back_to_136(path)
    Database(path).migrate()
    assert _rule(path) == {}
    assert _taken_over(path) == []
    assert SettingsStore(Database(path)).values() == {"PORTAL_TITLE": "Testportal"}


def test_migration_137_keeps_the_old_rule_where_automic_is_connected(tmp_path: Path) -> None:
    path = tmp_path / "portal.sqlite3"
    database = Database(path)
    database.migrate()
    before = {"AUTOMIC_URL": "https://automic.example.test/ae/api/v1", "AUTOMIC_CLIENT": "100"}
    SettingsStore(database).replace(before, "admin")
    _back_to_136(path)

    Database(path).migrate()

    assert Database(path).schema_version() == len(_MIGRATIONS)
    assert _rule(path) == {"AUTOMIC_AGENT_PARTS": "2", "AUTOMIC_AGENT_SEPARATOR": "_"}
    stored = SettingsStore(Database(path)).values()
    assert {key: stored[key] for key in before} == before
    assert len(stored) == len(before) + 2
    settings = load_automic_settings(stored)
    assert (settings.agent_separator, settings.agent_parts) == ("_", 2)
    # Dieselbe Zuordnung wie mit der festen Regel von 4.13.0 bis 4.14.x.
    index = ServerIndex(
        [AgentServer(7, "app01.example.com")],
        separator=settings.agent_separator,
        parts_before_name=settings.agent_parts,
    )
    assert index.find("AGENT_X_APP01.EXAMPLE.COM") == AgentServer(7, "app01.example.com")
    assert index.find("APP01.EXAMPLE.COM") is None
    assert _taken_over(path) == [
        (
            "Update auf 5.0.0",
            "Automic, Agent und Server: Trennzeichen _, 2 Teile vor dem Servernamen (wie bisher)",
        )
    ]


def test_migration_137_keeps_the_old_rule_where_runs_are_stored(tmp_path: Path) -> None:
    """Auch ohne Adresse: Wer Läufe im Verlauf hat, hat Automic benutzt."""
    path = tmp_path / "portal.sqlite3"
    database = Database(path)
    database.migrate()
    repository = AutomicRepository(database)
    runs = [parse_run(row(number, agent="AGENT_X_APP01.EXAMPLE.COM")) for number in (1, 2, 3)]
    assert repository.store(runs, now=NOW) == 3
    _back_to_136(path)

    Database(path).migrate()

    assert _rule(path) == {"AUTOMIC_AGENT_PARTS": "2", "AUTOMIC_AGENT_SEPARATOR": "_"}
    assert len(_taken_over(path)) == 1
    assert AutomicRepository(Database(path)).count() == 3


def test_migration_137_leaves_a_set_rule_alone_and_runs_twice(tmp_path: Path) -> None:
    path = tmp_path / "portal.sqlite3"
    database = Database(path)
    database.migrate()
    SettingsStore(database).replace(
        {"AUTOMIC_URL": "https://automic.example.test/ae/api/v1", "AUTOMIC_AGENT_PARTS": "1"},
        "admin",
    )
    _back_to_136(path)
    Database(path).migrate()
    # Was schon eingestellt ist, bleibt, und das Trennzeichen kommt nicht dazu.
    assert _rule(path) == {"AUTOMIC_AGENT_PARTS": "1"}
    assert _taken_over(path) == []

    SettingsStore(Database(path)).replace({"AUTOMIC_AGENT_PARTS": ""}, "admin")
    for _ in range(2):
        _back_to_136(path)
        Database(path).migrate()
    assert _rule(path) == {"AUTOMIC_AGENT_PARTS": "2", "AUTOMIC_AGENT_SEPARATOR": "_"}
    assert len(_taken_over(path)) == 1
