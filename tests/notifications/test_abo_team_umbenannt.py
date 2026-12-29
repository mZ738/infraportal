"""Der Teamfilter eines Abonnements folgt der Umbenennung des Teams."""

from __future__ import annotations

from pathlib import Path

from infraportal.db import Database
from infraportal.suggestions import SuggestionStore


def test_team_filter_follows_the_rename(tmp_path: Path) -> None:
    database = Database(tmp_path / "test.sqlite3")
    database.migrate()
    with database.transaction() as conn:
        conn.execute(
            "INSERT INTO monitor_receivers (id, name, kind, created_at, updated_at)"
            " VALUES (1, 'Postfach', 'email', '2026-01-01', '2026-01-01')"
        )
        for team in ("Betrieb", "Netz"):
            conn.execute(
                "INSERT INTO user_subscriptions (monitor_receiver_id, area, team, created_at,"
                " updated_at) VALUES (1, 'server', ?, '2026-01-01', '2026-01-01')",
                (team,),
            )
    SuggestionStore(database, ("firewall", "systems")).rename(
        "team", "Betrieb", "Plattform", apply_to_records=True
    )
    with database.connect() as conn:
        found = [row["team"] for row in conn.execute("SELECT team FROM user_subscriptions")]
    assert sorted(found) == ["Netz", "Plattform"]
