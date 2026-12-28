"""Seit 3.42.0: Push-Prüfungen der Anwendung Monitoring - API, Stand, veraltet, Seite, Regeln."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from infraportal.db import Database
from infraportal.env import ConfigError
from infraportal.monitoring.config import MonitoringSettings
from infraportal.monitoring.pushchecks import (
    STATE_STALE,
    PushCheckError,
    PushCheckRepository,
    ReportedCheck,
    parse_checks,
    push_families,
)
from infraportal.monitoring.rules import PUSH_CHECK_FAILS, PUSH_CHECK_STALE, RuleInputs, rule_file
from infraportal.repository import ROLE_VIEWER, Repository
from infraportal.teams import parse_rules

from ..conftest import base_env, csrf_from, load_settings_api, login, make_client

TOKEN = "t" * 40
READ = "r" * 40
AUTH = {"Authorization": f"Bearer {TOKEN}"}
READ_AUTH = {"Authorization": f"Bearer {READ}"}
NOW = datetime(2026, 12, 4, 8, 0, tzinfo=UTC)
OTHER = "Ein-anderes-Passwort-2026!"


def payload(*checks: dict, collector: str = "verwaltung01.firma.example") -> dict:
    return {
        "collector": collector,
        "checks": list(checks) or [{"name": "Lauf Mandant 1", "status": "ok"}],
    }


def repo(tmp_path: Path) -> PushCheckRepository:
    database = Database(tmp_path / "portal.sqlite3")
    database.migrate()
    return PushCheckRepository(database)


@pytest.fixture
def api_client(tmp_path: Path):
    settings = load_settings_api({**base_env(tmp_path), "API_TOKEN": TOKEN, "API_READ_TOKEN": READ})
    with make_client(settings) as client:
        yield client, settings


def test_store_keeps_status_since_while_unchanged(tmp_path: Path) -> None:
    repository = repo(tmp_path)
    first = [ReportedCheck("Lauf A", "ok"), ReportedCheck("Lauf B", "critical", "kein Log", 60)]
    assert repository.store("host", first, NOW) == (2, 0)
    later = NOW + timedelta(hours=1)
    assert repository.store("host", [ReportedCheck("lauf a", "ok")], later) == (0, 1)
    a = next(check for check in repository.all() if check.name == "Lauf A")
    # Groß-/Kleinschreibung zählt nicht; der Name bleibt wie beim Anlegen.
    assert (a.reported_at, a.status_since) == (later, NOW)
    repository.store("host2", [ReportedCheck("Lauf A", "warning", "langsam")], later)
    a = repository.get(a.id)
    assert a is not None
    assert (a.status, a.message, a.collector, a.status_since) == (
        "warning",
        "langsam",
        "host2",
        later,
    )


def test_state_and_staleness(tmp_path: Path) -> None:
    repository = repo(tmp_path)
    repository.store(
        "host",
        [ReportedCheck("Eigen", "critical", "kein Log", 60), ReportedCheck("Vorgabe", "ok")],
        NOW,
    )
    states = {c.name: c.state(NOW + timedelta(minutes=90), 1440) for c in repository.all()}
    assert states == {"Eigen": "critical", "Vorgabe": "ok"}
    # Das Anderthalbfache des Abstands: 60 → 90 Minuten, Vorgabe 1440 → 36 Stunden.
    states = {c.name: c.state(NOW + timedelta(minutes=91), 1440) for c in repository.all()}
    assert states == {"Eigen": STATE_STALE, "Vorgabe": "ok"}
    states = {c.name: c.state(NOW + timedelta(hours=37), 1440) for c in repository.all()}
    assert states == {"Eigen": STATE_STALE, "Vorgabe": STATE_STALE}


def test_metrics_only_for_findings(tmp_path: Path) -> None:
    repository = repo(tmp_path)
    repository.store(
        "host",
        [
            ReportedCheck("Gut", "ok"),
            ReportedCheck("Schlecht", "critical", "kein aktuelles Log", 1440),
            ReportedCheck("Langsam", "warning", "", 1440),
            ReportedCheck("Still", "ok", "", 10),
        ],
        NOW,
    )
    now = NOW + timedelta(minutes=30)
    text = "\n".join(f.render() for f in push_families(repository.all(), now, 1440))
    problems = [line for line in text.splitlines() if line.startswith("portal_push_check_problem{")]
    assert len(problems) == 2
    assert any(
        'message="kein aktuelles Log"' in line and 'status="critical"' in line for line in problems
    )
    stale = [
        line for line in text.splitlines() if line.startswith("portal_push_check_stale_minutes{")
    ]
    assert len(stale) == 1
    assert 'name="Still"' in stale[0]
    assert 'expected="10"' in stale[0]
    assert stale[0].endswith(" 30")
    assert "Gut" not in text
    for state, count in (("ok", 1), ("warning", 1), ("critical", 1), ("stale", 1)):
        assert f'portal_push_checks{{state="{state}"}} {count}' in text


def test_rules() -> None:
    inputs = RuleInputs(
        settings=MonitoringSettings(),
        base_url="https://portal.example.test",
        forecast_warn_days=14,
        systems=False,
        certificates=False,
        endpoints=False,
    )
    groups = {g["name"]: g["rules"] for g in rule_file(inputs)["groups"]}
    rules = groups["portal-push-pruefungen"]
    found = {(r["alert"], r["labels"]["severity"], r["expr"]) for r in rules}
    assert found == {
        (PUSH_CHECK_FAILS, "warning", 'portal_push_check_problem{status="warning"} == 1'),
        (PUSH_CHECK_FAILS, "critical", 'portal_push_check_problem{status="critical"} == 1'),
        (PUSH_CHECK_STALE, "critical", "portal_push_check_stale_minutes"),
    }
    assert all(
        r["annotations"]["url"] == "https://portal.example.test/monitoring/push" for r in rules
    )
    critical = next(
        r for r in rules if r["labels"]["severity"] == "critical" and r["alert"] == PUSH_CHECK_FAILS
    )
    assert "{{ else }}kritisch{{ end }}" in critical["annotations"]["summary"]


@pytest.mark.parametrize(
    ("change", "field"),
    [
        ({"collector": ""}, "collector"),
        ({"checks": []}, "checks"),
        ({"checks": [{"status": "ok"}]}, "checks[0].name"),
        ({"checks": [{"name": "A", "status": "fehler"}]}, "checks[0].status"),
        ({"checks": [{"name": "A", "status": "ok", "message": 5}]}, "checks[0].message"),
        ({"checks": [{"name": "A", "status": "ok", "interval_minutes": 0}]}, "checks[0].interval"),
        (
            {"checks": [{"name": "A", "status": "ok", "interval_minutes": True}]},
            "checks[0].interval",
        ),
        (
            {"checks": [{"name": "A", "status": "ok"}, {"name": "a", "status": "ok"}]},
            "checks[1].name",
        ),
        ({"checks": [{"name": "A" * 201, "status": "ok"}]}, "checks[0].name"),
    ],
)
def test_parse_names_the_wrong_field(change: dict, field: str) -> None:
    with pytest.raises(PushCheckError) as caught:
        parse_checks({**payload(), **change})
    assert str(caught.value).startswith(field)


def test_api_stores_and_lists(api_client) -> None:
    client, _settings = api_client
    body = payload(
        {
            "name": "Lauf Mandant 1",
            "status": "ok",
            "message": "Exit-Code 0",
            "interval_minutes": 360,
        },
        {"name": "Lauf Mandant 2", "status": "critical", "message": "kein aktuelles Log"},
    )
    answer = client.post("/api/v1/monitoring/checks", json=body, headers=AUTH)
    assert answer.status_code == 200, answer.text
    assert answer.json() == {"added": 2, "updated": 0, "default_interval_minutes": 1440}
    again = client.post("/api/v1/monitoring/checks", json=body, headers=AUTH)
    assert again.json()["updated"] == 2
    rows = client.get("/api/v1/monitoring/checks", headers=READ_AUTH).json()
    assert [(r["name"], r["state"], r["interval_minutes"]) for r in rows] == [
        ("Lauf Mandant 1", "ok", 360),
        ("Lauf Mandant 2", "critical", 1440),
    ]
    assert rows[0]["collector"] == "verwaltung01.firma.example"


def test_api_refuses_bad_tokens_and_bodies(api_client) -> None:
    client, _ = api_client
    assert client.post("/api/v1/monitoring/checks", json=payload()).status_code == 401
    assert (
        client.post("/api/v1/monitoring/checks", json=payload(), headers=READ_AUTH).status_code
        == 403
    )
    assert client.get("/api/v1/monitoring/checks").status_code == 401
    bad = client.post("/api/v1/monitoring/checks", json={"collector": "x"}, headers=AUTH)
    assert bad.status_code == 422
    assert "checks" in bad.json()["detail"]
    assert client.post("/api/v1/monitoring/checks", content=b"[", headers=AUTH).status_code == 422
    huge = b"{" + b" " * (1024 * 1024) + b"}"
    assert client.post("/api/v1/monitoring/checks", content=huge, headers=AUTH).status_code == 413


def test_api_is_gone_without_the_app(tmp_path: Path) -> None:
    env = {**base_env(tmp_path), "API_TOKEN": TOKEN, "APPS_DISABLED": "monitoring"}
    with make_client(load_settings_api(env)) as client:
        assert (
            client.post("/api/v1/monitoring/checks", json=payload(), headers=AUTH).status_code
            == 404
        )


def test_page_shows_and_deletes(api_client) -> None:
    client, settings = api_client
    client.post(
        "/api/v1/monitoring/checks",
        json=payload(
            {"name": "Lauf gut", "status": "ok"},
            {"name": "Lauf kaputt", "status": "critical", "message": "Exit-Code 1"},
            {"name": "Lauf still", "status": "ok", "interval_minutes": 10},
        ),
        headers=AUTH,
    )
    with Database(settings.database_path).transaction() as conn:
        conn.execute(
            "UPDATE push_checks SET reported_at = '2026-01-01T00:00:00Z' WHERE name = 'Lauf still'"
        )
    assert login(client).status_code == 303
    page = client.get("/monitoring/push").text
    assert "Exit-Code 1" in page
    assert 'class="pill state-critical"' in page
    assert 'class="pill state-stale"' in page
    assert page.index("Lauf kaputt") < page.index("Lauf still") < page.index("Lauf gut")
    check_id = next(
        c.id
        for c in PushCheckRepository(Database(settings.database_path)).all()
        if c.name == "Lauf gut"
    )
    token = csrf_from(page)
    gone = client.post(
        f"/monitoring/push/{check_id}/delete", data={"csrf_token": token}, follow_redirects=False
    )
    assert gone.status_code == 303
    assert [c.name for c in PushCheckRepository(Database(settings.database_path)).all()] == [
        "Lauf kaputt",
        "Lauf still",
    ]
    with closing(sqlite3.connect(settings.database_path)) as conn:
        audit = conn.execute(
            "SELECT action, target FROM audit_log WHERE action = 'Gemeldete Prüfung löschen'"
        ).fetchall()
    assert audit == [("Gemeldete Prüfung löschen", "Lauf gut")]


def test_viewer_sees_but_cannot_delete(api_client) -> None:
    client, settings = api_client
    client.post("/api/v1/monitoring/checks", json=payload(), headers=AUTH)
    Repository(Database(settings.database_path)).create_user(
        "leser", OTHER, ROLE_VIEWER, must_change_password=False
    )
    assert login(client, "leser", OTHER).status_code == 303
    page = client.get("/monitoring/push")
    assert page.status_code == 200
    assert "Lauf Mandant 1" in page.text
    assert "/delete" not in page.text
    (check,) = PushCheckRepository(Database(settings.database_path)).all()
    answer = client.post(
        f"/monitoring/push/{check.id}/delete",
        data={"csrf_token": csrf_from(page.text)},
        follow_redirects=False,
    )
    assert answer.status_code in (303, 403)
    assert PushCheckRepository(Database(settings.database_path)).all() != []


def test_team_from_rules_payload_and_button(tmp_path: Path) -> None:
    """Seit 3.45.0: Regeln greifen nur beim Anlegen, ein mitgeschicktes team immer."""
    repository = repo(tmp_path)
    rules = parse_rules(["Backup * = Betrieb", "* = Rest"])
    checks = [
        ReportedCheck("Backup Mandant 1", "ok"),
        ReportedCheck("Lauf X", "ok", team="Finanzen"),
    ]
    assert repository.store("host", checks, NOW, rules) == (2, 0)
    teams = {check.name: check.team for check in repository.all()}
    assert teams == {"Backup Mandant 1": "Betrieb", "Lauf X": "Finanzen"}
    # Spätere Meldung ohne team und mit anderen Regeln ändert nichts ...
    repository.store(
        "host", [ReportedCheck("Backup Mandant 1", "ok")], NOW, parse_rules(["* = Neu"])
    )
    # ... eine mit team schon.
    repository.store("host", [ReportedCheck("Lauf X", "ok", team="Team A")], NOW)
    teams = {check.name: check.team for check in repository.all()}
    assert teams == {"Backup Mandant 1": "Betrieb", "Lauf X": "Team A"}
    repository.store("host", [ReportedCheck("Ohne", "ok")], NOW)
    assert repository.apply_team_rules(parse_rules(["oh* = Betrieb"])) == 1
    assert repository.apply_team_rules(parse_rules(["* = Anders"])) == 0
    assert {check.team for check in repository.all()} == {"Betrieb", "Team A"}


def test_parse_team_field() -> None:
    _, (check,) = parse_checks(payload({"name": "A", "status": "ok", "team": "  Betrieb  "}))
    assert check.team == "Betrieb"
    with pytest.raises(PushCheckError, match=r"^checks\[0\]\.team"):
        parse_checks(payload({"name": "A", "status": "ok", "team": "x" * 201}))


def test_api_team_and_rules(tmp_path: Path) -> None:
    env = {
        **base_env(tmp_path),
        "API_TOKEN": TOKEN,
        "API_READ_TOKEN": READ,
        "MONITORING_PUSH_TEAM_RULES": "Lauf * = Betrieb",
    }
    with make_client(load_settings_api(env)) as client:
        body = payload(
            {"name": "Lauf 1", "status": "ok"}, {"name": "B", "status": "ok", "team": "Team A"}
        )
        assert client.post("/api/v1/monitoring/checks", json=body, headers=AUTH).status_code == 200
        rows = client.get("/api/v1/monitoring/checks", headers=READ_AUTH).json()
        assert [(r["name"], r["team"]) for r in rows] == [("B", "Team A"), ("Lauf 1", "Betrieb")]
    with pytest.raises(ConfigError, match="MONITORING_PUSH_TEAM_RULES: Zeile 1"):
        load_settings_api(
            {**base_env(tmp_path), "MONITORING_PUSH_TEAM_RULES": "kein Gleichheitszeichen"}
        )


def test_page_sets_team(api_client) -> None:
    client, settings = api_client
    client.post("/api/v1/monitoring/checks", json=payload(), headers=AUTH)
    (check,) = PushCheckRepository(Database(settings.database_path)).all()
    assert login(client).status_code == 303
    overview = client.get("/monitoring/push").text
    assert f'href="/monitoring/push/{check.id}"' in overview
    assert "fehlt" in overview
    page = client.get(f"/monitoring/push/{check.id}")
    assert page.status_code == 200
    token = csrf_from(page.text)
    empty = client.post(
        f"/monitoring/push/{check.id}/team", data={"csrf_token": token, "team": " "}
    )
    assert empty.status_code == 400
    assert "Bitte das Sachgebiet angeben." in empty.text
    saved = client.post(
        f"/monitoring/push/{check.id}/team",
        data={"csrf_token": token, "team": "Betrieb"},
        follow_redirects=False,
    )
    assert saved.status_code == 303
    assert PushCheckRepository(Database(settings.database_path)).get(check.id).team == "Betrieb"
    with closing(sqlite3.connect(settings.database_path)) as conn:
        audit = conn.execute(
            "SELECT target FROM audit_log WHERE action = 'Gemeldete Prüfung: Sachgebiet setzen'"
        ).fetchall()
    assert audit == [("Lauf Mandant 1: Betrieb",)]
    assert client.get("/monitoring/push/999").status_code == 404


def test_viewer_cannot_set_team(api_client) -> None:
    client, settings = api_client
    client.post("/api/v1/monitoring/checks", json=payload(), headers=AUTH)
    Repository(Database(settings.database_path)).create_user(
        "leser", OTHER, ROLE_VIEWER, must_change_password=False
    )
    assert login(client, "leser", OTHER).status_code == 303
    (check,) = PushCheckRepository(Database(settings.database_path)).all()
    page = client.get(f"/monitoring/push/{check.id}")
    assert page.status_code == 200
    assert '/team"' not in page.text
    answer = client.post(
        f"/monitoring/push/{check.id}/team",
        data={"csrf_token": csrf_from(page.text), "team": "Betrieb"},
        follow_redirects=False,
    )
    assert answer.status_code == 403
    assert PushCheckRepository(Database(settings.database_path)).get(check.id).team == ""


def test_metrics_carry_team_only_when_set(tmp_path: Path) -> None:
    repository = repo(tmp_path)
    repository.store(
        "host",
        [
            ReportedCheck("Mit", "critical", team="Betrieb"),
            ReportedCheck("Ohne", "critical"),
        ],
        NOW,
    )
    problem, _stale, _counts = push_families(repository.all(), NOW, 1440)
    labels = {sample[0]["name"]: sample[0] for sample in problem.samples}
    assert labels["Mit"]["sachgebiet"] == "Betrieb"
    assert "sachgebiet" not in labels["Ohne"]
