"""Seit 3.67.0: Lauf abbrechen und neu starten; Laufzeitstatistik je Objekt."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import timedelta
from pathlib import Path

from infraportal.automic.client import ACTION_CANCEL, ACTION_RESTART, AutomicClient, parse_run
from infraportal.automic.evaluate import (
    KIND_LONG,
    KIND_SHORT,
    STATS_MIN_RUNS,
    evaluate,
    profile,
    unusual_runs,
)
from infraportal.automic.metrics import automic_families
from infraportal.automic.repository import AutomicRepository
from infraportal.db import Database
from infraportal.monitoring.config import MonitoringSettings
from infraportal.monitoring.rules import RuleInputs, automic_rules
from infraportal.repository import ROLE_USER, ROLE_VIEWER

from .fake import NOW, SETTINGS, FakeAutomic, row
from .test_web import as_user, configured, fake_of, fill  # noqa: F401 - Fixture


def _history(
    name: str, minutes: list[int], *, first_id: int = 100, type: str = "JOBS"
) -> list[dict]:
    """Gelungene Läufe, einer je Stunde rückwärts ab NOW, mit den Laufzeiten in Minuten."""
    found = []
    for index, length in enumerate(minutes):
        start = NOW - timedelta(hours=index + 1)
        end = start + timedelta(minutes=length)
        item = row(first_id + index, name, type=type, activation=start, end=end)
        item["runtime"] = length * 60
        found.append(item)
    return found


def _repo(tmp_path: Path, rows: list[dict]) -> AutomicRepository:
    database = Database(tmp_path / "a.db")
    database.migrate()
    repository = AutomicRepository(database)
    repository.store([parse_run(item) for item in rows], now=NOW)
    return repository


def test_profile_needs_ten_runs_and_uses_tukey_fences(tmp_path: Path) -> None:
    repository = _repo(tmp_path, _history("JOBS.A", [10] * 12 + [12] * 8))
    runs = repository.recent_ok(30)["JOBS.A"]
    assert len(runs) == 20
    assert runs[0].run_id == 100  # neueste zuerst
    learned = profile(runs)
    assert learned is not None
    assert learned.median == 600
    assert learned.upper >= learned.median + 300
    # Beides muss gelten: unter Q1 - 3 x Quartilsabstand (240 s) und unter dem halben Median.
    assert learned.lower == 240
    assert profile(runs[: STATS_MIN_RUNS - 1]) is None


def test_a_long_running_and_a_short_run_are_unusual(tmp_path: Path) -> None:
    rows = [
        *_history("JOBS.LANG", [10] * 15, first_id=100),
        # Der jüngste gelungene Lauf war nach 2 Minuten fertig, sonst 20.
        *_history("JOBS.KURZ", [2] + [20] * 15, first_id=200),
        row(
            300,
            "JOBS.LANG",
            status=1550,
            end=None,
            activation=NOW - timedelta(minutes=50),
            status_text="Active",
        ),
    ]
    repository = _repo(tmp_path, rows)
    found = unusual_runs(repository.open_runs(), repository.recent_ok(31), SETTINGS, NOW)
    kinds = {(item.run.name, item.kind) for item in found}
    assert kinds == {("JOBS.LANG", KIND_LONG), ("JOBS.KURZ", KIND_SHORT)}
    # Meldet die Grenze aus der Schätzung den Lauf schon, steht er nur dort.
    skipped = unusual_runs(
        repository.open_runs(), repository.recent_ok(31), SETTINGS, NOW, skip=[300]
    )
    assert {item.kind for item in skipped} == {KIND_SHORT}


def test_short_jobs_and_sleepers_are_left_alone(tmp_path: Path) -> None:
    rows = [
        *_history("JOBS.SEKUNDEN", [1] + [1] * 15, first_id=100),
        row(
            300,
            "JOBS.SEKUNDEN",
            status=1701,
            end=None,
            activation=NOW - timedelta(hours=3),
            status_text="Sleeping",
        ),
    ]
    repository = _repo(tmp_path, rows)
    assert unusual_runs(repository.open_runs(), repository.recent_ok(31), SETTINGS, NOW) == []


def test_metrics_and_rules_carry_the_unusual_runs(tmp_path: Path) -> None:
    repository = _repo(tmp_path, _history("JOBS.KURZ", [2] + [20] * 15))
    result = evaluate(repository, SETTINGS, NOW)
    text = "".join(f.render() for f in automic_families(result, SETTINGS))
    assert 'portal_automic_run_unusual_seconds{kind="kurz"' in text
    assert 'median_seconds="1200"' in text
    rules = automic_rules(
        RuleInputs(MonitoringSettings(config_dir="x"), None, 30, False, False, False)
    )
    names = {rule["alert"] for rule in rules}
    assert {"AutomicJobLaeuftLaengerAlsSonst", "AutomicJobKuerzerAlsSonst"} <= names


def test_client_sends_the_documented_body() -> None:
    fake = FakeAutomic(started_run_id=777)
    client = AutomicClient(SETTINGS, transport=fake)
    assert client.change_status(5, ACTION_RESTART) == 777
    client.change_status(6, ACTION_CANCEL)
    (m1, url1, _h1, body1), (_m2, url2, _h2, body2) = fake.requests
    assert m1 == "POST"
    assert url1.endswith("/100/executions/5/status")
    assert json.loads(body1 or b"") == {"action": "restart"}
    assert url2.endswith("/100/executions/6/status")
    assert json.loads(body2 or b"") == {"action": "cancel", "cancel": {"recursive": True}}


def _audit(settings) -> list[tuple[str, str, str]]:
    with closing(sqlite3.connect(settings.database_path)) as conn:
        return conn.execute(
            "SELECT action, target, outcome FROM audit_log WHERE action LIKE 'Automic-Lauf%'"
            " ORDER BY id"
        ).fetchall()


def test_users_cancel_running_and_restart_ended_runs(configured) -> None:  # noqa: F811
    client, settings = configured
    fill(settings)
    fake = fake_of(client)
    token = as_user(client, settings, "bedient", ROLE_USER)
    running = client.get("/automic/runs/2").text
    assert "Abbrechen …" in running
    assert "Neu starten …" not in running
    assert "Neu starten …" in client.get("/automic/runs/1").text
    confirm = client.get("/automic/runs/2/aktion?was=cancel")
    assert "Lauf abbrechen?" in confirm.text
    assert "JOBS.HAENGT" in confirm.text
    wrong = client.get("/automic/runs/1/aktion?was=cancel", follow_redirects=False)
    assert wrong.headers["location"].endswith("msg=not_allowed")
    unconfirmed = client.post(
        "/automic/runs/2/aktion",
        data={"csrf_token": token, "action": "cancel"},
        follow_redirects=False,
    )
    assert "msg=confirm" in unconfirmed.headers["location"]
    assert [m for m, _u, _h, _b in fake.requests if m == "POST"] == []
    done = client.post(
        "/automic/runs/2/aktion",
        data={"csrf_token": token, "action": "cancel", "confirm": "1"},
        follow_redirects=False,
    )
    assert done.headers["location"].endswith("/automic/runs/2?msg=cancelled")
    restarted = client.post(
        "/automic/runs/1/aktion",
        data={"csrf_token": token, "action": "restart", "confirm": "1"},
        follow_redirects=False,
    )
    assert restarted.headers["location"].endswith("msg=restarted&neu=9001")
    shown = client.get(restarted.headers["location"]).text
    assert "Neuer Lauf" in shown
    assert "9001" in shown
    assert [url.rsplit("/100", 1)[1] for m, url, _h, _b in fake.requests if m == "POST"] == [
        "/executions/2/status",
        "/executions/1/status",
    ]
    assert _audit(settings) == [
        ("Automic-Lauf abbrechen", "JOBS.HAENGT (Lauf 2)", "abgebrochen"),
        ("Automic-Lauf neu starten", "JOBS.FEHLER (Lauf 1), neuer Lauf 9001", "neu gestartet"),
    ]


def test_a_refusal_is_shown_and_logged(configured) -> None:  # noqa: F811
    client, settings = configured
    fill(settings)
    fake = fake_of(client)
    fake.status = 400
    token = as_user(client, settings, "bedient", ROLE_USER)
    answer = client.post(
        "/automic/runs/2/aktion",
        data={"csrf_token": token, "action": "cancel", "confirm": "1"},
    )
    assert "Automic hat abgelehnt: Automic antwortet mit HTTP 400" in answer.text
    assert _audit(settings) == [
        ("Automic-Lauf abbrechen", "JOBS.HAENGT (Lauf 2)", "fehlgeschlagen")
    ]


def test_viewers_see_no_buttons_and_cannot_act(configured) -> None:  # noqa: F811
    client, settings = configured
    fill(settings)
    fake = fake_of(client)
    token = as_user(client, settings, "liest", ROLE_VIEWER)
    assert "Abbrechen …" not in client.get("/automic/runs/2").text
    assert client.get("/automic/runs/2/aktion?was=cancel").status_code == 403
    denied = client.post(
        "/automic/runs/2/aktion",
        data={"csrf_token": token, "action": "cancel", "confirm": "1"},
    )
    assert denied.status_code == 403
    assert [m for m, _u, _h, _b in fake.requests if m == "POST"] == []
