"""Vorlagen der Aufgaben folgen dem Team, wenn es umbenannt oder zusammengelegt wird."""

from __future__ import annotations

from pathlib import Path

import pytest

from infraportal.db import Database
from infraportal.suggestions import SuggestionStore


@pytest.mark.parametrize("table", ["task_templates", "task_checklist_templates"])
def test_templates_follow_the_team(tmp_path: Path, table: str) -> None:
    database = Database(tmp_path / "test.sqlite3")
    database.migrate()
    with database.transaction() as conn:
        for team, name in (
            ("Betrieb", "Patchen"),
            ("Betrieb", "Abnahme"),
            ("Netz", "patchen"),
            ("Netz", "Rückbau"),
        ):
            conn.execute(
                f"INSERT INTO {table} (team, name, created_at, updated_at)"  # noqa: S608
                " VALUES (?, ?, '2026-01-01', '2026-01-01')",
                (team, name),
            )
    store = SuggestionStore(database, ("tasks",))

    def found() -> set[tuple[str, str]]:
        with database.connect() as conn:
            rows = conn.execute(f"SELECT team, name FROM {table}").fetchall()  # noqa: S608
        return {(row["team"], row["name"]) for row in rows}

    store.rename("team", "Betrieb", "Netz", apply_to_records=True)
    assert found() == {
        ("Netz", "patchen"),
        ("Netz", "Rückbau"),
        ("Netz", "Patchen (Betrieb)"),
        ("Netz", "Abnahme"),
    }
    store.rename("team", "Netz", "NETZ", apply_to_records=True)
    assert {team for team, _ in found()} == {"NETZ"}
    assert len(found()) == 4


def test_repositories_follow_the_team(tmp_path: Path) -> None:
    """Sonst sieht ein auf das Team eingeschränkter Benutzer sein Repository nicht mehr."""
    database = Database(tmp_path / "test.sqlite3")
    database.migrate()
    with database.transaction() as conn:
        conn.execute(
            "INSERT INTO git_repos (team, name, description, created_by, created_at)"
            " VALUES ('Betrieb', 'skripte', '', 'admin', '2026-01-01')"
        )
    SuggestionStore(database, ("tasks", "git")).rename(
        "team", "betrieb", "Plattform", apply_to_records=True
    )
    with database.connect() as conn:
        assert conn.execute("SELECT team FROM git_repos").fetchone()["team"] == "Plattform"
