"""Seit 3.63.0: Befunde aus einem Ereignis als geklärt markieren.

„Unerwarteter Neustart“ und „Geplante Aufgabe fehlgeschlagen“ lassen sich je Server bis zum
jüngsten Ereignis als geklärt markieren: Bis dahin zählt nichts mehr, ein späteres Ereignis
meldet sich wieder. Der Alarm trägt den Zeitpunkt des Ereignisses.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import Settings
from infraportal.db import Database, utc_now
from infraportal.monitoring import metrics, rules
from infraportal.monitoring.alertmanager import Alert
from infraportal.repository import ROLE_VIEWER, Repository
from infraportal.systems.checks import Findings
from infraportal.systems.cleared import Cleared, Mark
from infraportal.web import create_app

from ..conftest import base_env, csrf_from, load_settings_api, login, name_person
from ..monitoring.test_monitoring import bundle
from .conftest import AUTH, OTHER, READ_TOKEN, REPORT, TOKEN, report
from .test_pruefungen import stamp, task

PAGE = "/systems/systems/1"
CLEAR = "/systems/systems/1/clear"
FAILED = 1
NOW = datetime.now(UTC).replace(microsecond=0)
FIRST = NOW - timedelta(days=3)
SECOND = NOW - timedelta(days=1)


def event(moment: datetime, number: str = "41") -> dict:
    return {"time": stamp(moment), "id": number, "source": "Microsoft-Windows-Kernel-Power"}


def send(client: TestClient, *, events: list[dict], tasks: list[dict]) -> None:
    data = report(events=events, tasks=tasks)
    assert client.post(REPORT, json=data, headers=AUTH).status_code == 200


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return load_settings_api(
        {**base_env(tmp_path), "API_TOKEN": TOKEN, "API_READ_TOKEN": READ_TOKEN}
    )


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    app = create_app(settings, start_scheduler=False)
    with TestClient(app, base_url="https://portal.example.test") as client:
        send(
            client,
            events=[event(FIRST), event(SECOND, "6008")],
            tasks=[
                task("\\Sicherung", FAILED, last_run=stamp(NOW - timedelta(hours=5))),
                task("\\Bericht", FAILED),
            ],
        )
        login(client)
        yield client


def findings(client: TestClient) -> Findings:
    systems = client.app.state.systems.state  # type: ignore[attr-defined]
    return systems.checks.assess_one(systems.repository.get_system(1), utc_now())


def clear(client: TestClient, kind: str, name: str = "", **more: str):
    token = csrf_from(client.get("/account").text)
    data = {"csrf_token": token, "kind": kind, "name": name, **more}
    return client.post(CLEAR, data=data, follow_redirects=False)


def audit(settings: Settings) -> list[tuple[str, str]]:
    with closing(sqlite3.connect(settings.database_path)) as conn:
        return conn.execute("SELECT action, target FROM audit_log ORDER BY id").fetchall()


def test_mark_covers_up_to_its_moment_only() -> None:
    mark = Mark(SECOND, "admin", NOW)
    done = Cleared(restart=mark, tasks={"\\A": mark})
    assert done.covers_restart(FIRST)
    assert done.covers_restart(SECOND)
    assert not done.covers_restart(SECOND + timedelta(seconds=1))
    assert done.covers_task("\\A", SECOND)
    assert done.covers_task("\\A", None)
    assert not done.covers_task("\\A", NOW)
    assert not done.covers_task("\\B", FIRST)
    assert not Cleared().covers_restart(FIRST)


def test_restart_is_cleared_until_the_latest_event_and_a_new_one_counts_again(
    client: TestClient, settings: Settings
) -> None:
    assert len(findings(client).restarts) == 2
    page = client.get(PAGE).text
    assert "Als geklärt markieren" in page
    answer = clear(client, "restart", reason="  Stromausfall,   USV getauscht ")
    assert answer.status_code == 303
    assert "msg=cleared_on" in answer.headers["location"]
    found = findings(client)
    assert found.restarts == ()
    assert len(found.cleared_restarts) == 2
    page = client.get(PAGE).text
    assert "geklärt von admin" in page
    shown = name_person(settings.database_path, "admin", "Muster, Kim")
    assert f"geklärt von {shown}" in client.get(PAGE).text
    assert "Stromausfall, USV getauscht" in page
    assert "Wieder öffnen" in page
    actions = audit(settings)
    assert any(
        action == "Befund als geklärt markieren" and "Unerwarteter Neustart, bis" in target
        for action, target in actions
    )
    # Ein neuer Neustart nach dem Markieren meldet sich wieder, die alten bleiben geklärt.
    later = NOW - timedelta(minutes=5)
    send(client, events=[event(FIRST), event(SECOND, "6008"), event(later)], tasks=[])
    found = findings(client)
    assert [e.occurred_at for e in found.restarts] == [later]
    assert len(found.cleared_restarts) == 2


def test_restart_can_be_reopened(client: TestClient, settings: Settings) -> None:
    clear(client, "restart")
    answer = clear(client, "restart", reopen="1")
    assert answer.status_code == 303
    assert "msg=cleared_off" in answer.headers["location"]
    assert len(findings(client).restarts) == 2
    reopened = [target for action, target in audit(settings) if action == "Befund wieder öffnen"]
    assert len(reopened) == 1
    assert reopened[0].endswith(": Unerwarteter Neustart")


def test_task_is_cleared_for_this_run_only(client: TestClient) -> None:
    assert {t.path for t in findings(client).failed_tasks} == {"\\Sicherung", "\\Bericht"}
    assert clear(client, "task", "\\Sicherung").status_code == 303
    found = findings(client)
    assert {t.path for t in found.failed_tasks} == {"\\Bericht"}
    assert {t.path for t in found.cleared_tasks} == {"\\Sicherung"}
    page = client.get(PAGE).text
    assert "geklärt von admin" in page
    # Derselbe Fehllauf noch einmal gemeldet: bleibt geklärt.
    same = task("\\Sicherung", FAILED, last_run=stamp(NOW - timedelta(hours=5)))
    send(client, events=[], tasks=[same, task("\\Bericht", FAILED)])
    assert {t.path for t in findings(client).failed_tasks} == {"\\Bericht"}
    # Ein neuer Fehllauf meldet sich wieder.
    again = task("\\Sicherung", FAILED, last_run=stamp(NOW - timedelta(minutes=1)))
    send(client, events=[], tasks=[again, task("\\Bericht", FAILED)])
    found = findings(client)
    assert {t.path for t in found.failed_tasks} == {"\\Sicherung", "\\Bericht"}
    assert found.cleared_tasks == ()


def test_unknown_things_cannot_be_cleared(client: TestClient, settings: Settings) -> None:
    assert clear(client, "task", "\\Gibtsnicht").status_code == 404
    assert clear(client, "service", "appdienst").status_code == 404
    assert clear(client, "restart", "name").status_code == 404
    send(client, events=[], tasks=[])
    assert clear(client, "restart").status_code == 404
    with closing(sqlite3.connect(settings.database_path)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM check_cleared").fetchone()[0] == 0


def test_viewer_sees_the_state_but_may_not_change_it(
    client: TestClient, settings: Settings
) -> None:
    clear(client, "task", "\\Sicherung")
    Repository(Database(settings.database_path)).create_user(
        "mit", OTHER, ROLE_VIEWER, apps=["systems"]
    )
    client.cookies.clear()
    login(client, "mit", OTHER)
    page = client.get(PAGE).text
    assert "geklärt von admin" in page
    assert "/clear" not in page
    assert clear(client, "restart").status_code == 403
    assert clear(client, "task", "\\Sicherung", reopen="1").status_code == 403


def test_metric_and_rule_carry_the_moment_of_the_restart(client: TestClient) -> None:
    text = client.get(
        "/api/v1/monitoring/metrics", headers={"Authorization": f"Bearer {READ_TOKEN}"}
    ).text
    stamp_value = int(SECOND.timestamp())
    line = next(
        row
        for row in text.splitlines()
        if row.startswith("portal_system_restart_timestamp_seconds{")
    )
    assert line.endswith(f" {stamp_value}")
    assert 'check="restart"' in text
    clear(client, "restart")
    text = client.get(
        "/api/v1/monitoring/metrics", headers={"Authorization": f"Bearer {READ_TOKEN}"}
    ).text
    assert "portal_system_restart_timestamp_seconds{" not in text
    assert f'check="{metrics.CHECK_RESTART}"' not in text


def test_rules_mark_event_alerts_with_their_moment(tmp_path: Path) -> None:
    inputs = rules.RuleInputs(
        bundle(tmp_path), "https://portal.example.test", 30, True, True, False
    )
    by_name = {str(rule["alert"]): rule for rule in rules.system_rules(inputs)}
    for name in ("UnerwarteterNeustart", "GeplanteAufgabeFehlgeschlagen"):
        annotations = by_name[name]["annotations"]
        assert annotations[rules.OCCURRED_ANNOTATION] == "{{ $value }}", name  # type: ignore[index]
    restart = by_name["UnerwarteterNeustart"]
    assert "portal_system_restart_timestamp_seconds" in str(restart["expr"])
    assert 'portal_system_finding{check="restart"} == 1' in str(restart["expr"])
    assert rules.OCCURRED_ANNOTATION not in by_name["DienstSteht"]["annotations"]  # type: ignore[operator]


def test_alert_shows_the_event_instead_of_its_start() -> None:
    def alert(value: str | None) -> Alert:
        annotations = {} if value is None else {rules.OCCURRED_ANNOTATION: value}
        return Alert("f", {"alertname": "X"}, annotations, NOW, "active", (), ())

    moment = int(FIRST.timestamp())
    assert alert(str(moment)).since == FIRST
    assert alert(f"{moment:e}").occurred_at is not None
    # 1 = Zeitpunkt unbekannt (Aufgabe ohne letzte Ausführung), Unsinn und fehlend: Beginn.
    for value in ("1", "abc", "", None):
        assert alert(value).occurred_at is None, value
        assert alert(value).since == NOW
