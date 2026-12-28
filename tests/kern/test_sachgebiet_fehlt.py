"""Seit 3.45.0: Verwaltung → „Sachgebiet fehlt“ - Liste je Anwendung, Zuordnen, Regeln."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import pytest

from infraportal import teamgaps
from infraportal.config import load_settings
from infraportal.db import Database
from infraportal.monitoring.pushchecks import PushCheckRepository, ReportedCheck
from infraportal.repository import ROLE_USER, Repository

from ..conftest import base_env, csrf_from, login, make_client

NOW = datetime(2026, 12, 6, 8, 0, tzinfo=UTC)
OTHER = "Ein-anderes-Passwort-2026!"


def seed(path: Path) -> Database:
    database = Database(path)
    database.migrate()
    PushCheckRepository(database).store(
        "host",
        [ReportedCheck("Backup Mandant 1", "ok"), ReportedCheck("Mit", "ok", team="Betrieb")],
        NOW,
    )
    with database.transaction() as conn:
        conn.execute(
            "INSERT INTO sap_systems (sid, description, created_at) VALUES"
            " ('P01', 'Produktion', '2026-12-01T00:00:00Z'), ('Q01', '', '2026-12-01T00:00:00Z')"
        )
        conn.execute("INSERT INTO adwatch_groups (domain, name) VALUES ('firma', 'Gruppe-Admins')")
    return database


@pytest.fixture
def admin(tmp_path: Path):
    env = {
        **base_env(tmp_path),
        "SAP_TEAM_RULES": "P* = Team A",
        "MONITORING_PUSH_TEAM_RULES": "Backup * = Betrieb",
    }
    settings = load_settings(env)
    with make_client(settings) as client:
        seed(settings.database_path)
        assert login(client).status_code == 303
        yield client, settings


def ids_of(settings, table: str, column: str = "name") -> dict[str, int]:
    with closing(sqlite3.connect(settings.database_path)) as conn:
        return dict(conn.execute(f"SELECT {column}, id FROM {table}").fetchall())  # noqa: S608


def teams_of(settings, table: str, column: str = "name") -> dict[str, str]:
    with closing(sqlite3.connect(settings.database_path)) as conn:
        return dict(conn.execute(f"SELECT {column}, team FROM {table}").fetchall())  # noqa: S608


def test_page_lists_entries_without_team(admin) -> None:
    client, settings = admin
    page = client.get("/admin/team")
    assert page.status_code == 200
    text = page.text
    push_id = ids_of(settings, "push_checks")["Backup Mandant 1"]
    assert f'href="/monitoring/push/{push_id}"' in text
    assert 'href="/sap/systems/P01"' in text
    assert "Gruppe-Admins" in text
    assert ">Mit<" not in text  # hat ein Sachgebiet
    assert "Regeln anwenden" in text
    assert 'href="/admin/team" aria-current="page"' in text


def test_only_admins(admin, tmp_path: Path) -> None:
    client, settings = admin
    Repository(Database(settings.database_path)).create_user(
        "nutzer", OTHER, ROLE_USER, must_change_password=False
    )
    client.cookies.clear()
    assert login(client, "nutzer", OTHER).status_code == 303
    assert client.get("/admin/team").status_code == 403


def test_assign_sets_team_only_where_missing(admin) -> None:
    client, settings = admin
    token = csrf_from(client.get("/admin/team").text)
    sap = ids_of(settings, "sap_systems", "sid")
    answer = client.post(
        "/admin/team/zuordnen",
        data={
            "csrf_token": token,
            "section": "sap",
            f"id-{sap['P01']}": str(sap["P01"]),
            f"id-{sap['Q01']}": str(sap["Q01"]),
            "team": " Team A ",
        },
        follow_redirects=False,
    )
    assert answer.status_code == 303
    assert teams_of(settings, "sap_systems", "sid") == {"P01": "Team A", "Q01": "Team A"}
    with closing(sqlite3.connect(settings.database_path)) as conn:
        audit = conn.execute(
            "SELECT target FROM audit_log WHERE action = 'Sachgebiet zuordnen'"
        ).fetchall()
    assert audit == [("Team A (2): P01, Q01",)]
    # Ein gesetztes Sachgebiet überschreibt „Zuordnen“ nicht.
    assert (
        teamgaps.assign(Database(settings.database_path), "sap", [sap["P01"]], "Anders").names == ()
    )


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({"section": "sap", "team": ""}, "Bitte das Sachgebiet angeben."),
        ({"section": "sap", "team": "Team A"}, "Bitte mindestens einen Eintrag auswählen."),
        ({"section": "vulnerabilities", "team": "Team A", "id-1": "1"}, "nicht hier zuordnen"),
    ],
)
def test_assign_errors_at_the_field(admin, data: dict, message: str) -> None:
    client, settings = admin
    token = csrf_from(client.get("/admin/team").text)
    answer = client.post("/admin/team/zuordnen", data={"csrf_token": token, **data})
    assert answer.status_code == 400
    assert message in answer.text
    assert set(teams_of(settings, "sap_systems", "sid").values()) == {""}


def test_assign_needs_csrf(admin) -> None:
    client, settings = admin
    sap = ids_of(settings, "sap_systems", "sid")
    answer = client.post(
        "/admin/team/zuordnen",
        data={"section": "sap", f"id-{sap['P01']}": str(sap["P01"]), "team": "Team A"},
    )
    assert answer.status_code == 403
    assert teams_of(settings, "sap_systems", "sid")["P01"] == ""


def test_rules_button(admin) -> None:
    client, settings = admin
    token = csrf_from(client.get("/admin/team").text)
    answer = client.post("/admin/team/regeln", data={"csrf_token": token}, follow_redirects=False)
    assert answer.status_code == 303
    assert teams_of(settings, "sap_systems", "sid") == {"P01": "Team A", "Q01": ""}
    assert teams_of(settings, "push_checks")["Backup Mandant 1"] == "Betrieb"
    with closing(sqlite3.connect(settings.database_path)) as conn:
        audit = conn.execute(
            "SELECT target FROM audit_log WHERE action = 'Sachgebiet-Regeln anwenden'"
        ).fetchall()
    assert audit == [("sap: 1, push: 1",)]


def test_apply_rules_calls_only_due_appliers(tmp_path: Path) -> None:
    """Die Anwender kommen vom Aufrufer; gerufen wird nur, wo die Anwendung Regeln hat."""
    calls: list[tuple[str, tuple[str, ...]]] = []

    def applier(key: str, count: int) -> teamgaps.RuleApplier:
        def run(rules) -> int:
            calls.append((key, tuple(rule.text for rule in rules)))
            return count

        return run

    appliers = {"sap": applier("sap", 3), "push": applier("push", 5)}
    both = load_settings(
        {
            **base_env(tmp_path),
            "SAP_TEAM_RULES": "P* = Team A",
            "MONITORING_PUSH_TEAM_RULES": "Backup * = Betrieb",
        }
    )
    assert teamgaps.apply_rules(both, appliers) == {"sap": 3, "push": 5}
    assert calls == [("sap", ("P* = Team A",)), ("push", ("Backup * = Betrieb",))]
    calls.clear()
    only_sap = load_settings({**base_env(tmp_path), "SAP_TEAM_RULES": "P* = Team A"})
    assert teamgaps.apply_rules(only_sap, appliers) == {"sap": 3}
    assert calls == [("sap", ("P* = Team A",))]
    calls.clear()
    assert teamgaps.apply_rules(load_settings(base_env(tmp_path)), appliers) == {}
    assert calls == []


def test_automic_objects_without_rule(tmp_path: Path) -> None:
    env = {
        **base_env(tmp_path),
        "AUTOMIC_URL": "https://awi.example.test/ae/api/v1",
        "AUTOMIC_CLIENT": "100",
        "AUTOMIC_TOKEN": "x" * 20,
        "AUTOMIC_TEAM_RULES": "JOBS.FI.* = Finanzen",
    }
    settings = load_settings(env)
    database = Database(settings.database_path)
    database.migrate()
    with database.transaction() as conn:
        for run_id, name, kind in (
            (1, "JOBS.FI.LAUF", "JOBS"),
            (2, "JOBS.ANDERS", "JOBS"),
            (3, "REPORT.X", "REPORT"),
        ):
            conn.execute(
                "INSERT INTO automic_runs (run_id, name, type, activation_time, updated_at)"
                " VALUES (?, ?, ?, '2026-12-06T07:00:00Z', '2026-12-06T07:00:00Z')",
                (run_id, name, kind),
            )
    sections = {s.key: s for s in teamgaps.collect(database, settings)}
    automic = sections["automic"]
    assert [gap.name for gap in automic.gaps] == ["JOBS.ANDERS"]
    assert automic.gaps[0].url == "/automic/runs?q=JOBS.ANDERS"
    assert not automic.bulk


def test_admin_nav_counts_gaps(admin) -> None:
    client, _settings = admin
    # Push-Prüfung „Backup Mandant 1“, P01, Q01 und die AD-Gruppe.
    assert '<span class="tab-count">4</span>' in client.get("/admin/users").text


def test_vulnerability_hosts_without_server(tmp_path: Path) -> None:
    settings = load_settings(base_env(tmp_path))
    database = Database(settings.database_path)
    database.migrate()
    with database.transaction() as conn:
        conn.execute("INSERT INTO vuln_hosts (key, name) VALUES ('k1', 'host-ohne')")
    sections = {s.key: s for s in teamgaps.collect(database, settings)}
    (gap,) = sections["vulnerabilities"].gaps
    assert (gap.name, gap.detail) == ("host-ohne", "kein Server zugeordnet")
    assert gap.url == f"/vulnerabilities/hosts/{gap.id}"
