"""Seit 3.63.0: Das Portal merkt sich den frühesten Beginn eines Alarms.

Prometheus und der Alertmanager lassen einen Alarm nach einem Neustart neu beginnen; die
Spalte „Seit“ soll dann beim ersten Beginn bleiben.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import load_settings
from infraportal.db import Database
from infraportal.monitoring.alertmanager import Alert, AlertmanagerClient
from infraportal.monitoring.alertmemory import FORGET_MINUTES, AlertMemory
from infraportal.web import create_app

from ..conftest import base_env, login

NOW = datetime.now(UTC).replace(microsecond=0)
FIRST = NOW - timedelta(days=4)
AGAIN = NOW - timedelta(hours=3)


def alert(fingerprint: str, starts_at: datetime | None, **annotations: str) -> Alert:
    return Alert(
        fingerprint=fingerprint,
        labels={"alertname": "LaufwerkFastVoll", "severity": "warning", "server": "db01"},
        annotations={"summary": "Laufwerk fast voll", **annotations},
        starts_at=starts_at,
        state="active",
        silenced_by=(),
        inhibited_by=(),
    )


@pytest.fixture
def memory(tmp_path: Path) -> AlertMemory:
    database = Database(tmp_path / "portal.sqlite3")
    database.migrate()
    return AlertMemory(database)


def test_the_first_beginning_survives_a_restart_of_the_bundle(memory: AlertMemory) -> None:
    (seen,) = memory.observe([alert("a", FIRST)], FIRST)
    assert seen.since == FIRST
    assert not seen.restarted
    (seen,) = memory.observe([alert("a", AGAIN)], NOW)
    assert seen.starts_at == AGAIN
    assert seen.began_at == FIRST
    assert seen.since == FIRST
    assert seen.restarted


def test_an_alert_that_was_gone_for_long_begins_anew(memory: AlertMemory) -> None:
    memory.observe([alert("a", FIRST), alert("b", FIRST)], FIRST, forget=True)
    later = FIRST + timedelta(minutes=FORGET_MINUTES + 1)
    # „a“ ist noch aktiv und wird aufgefrischt, bevor vergessen wird; „b“ ist weg.
    memory.observe([alert("a", FIRST)], later, forget=True)
    seen = memory.observe([alert("a", AGAIN), alert("b", AGAIN)], NOW)
    assert [s.since for s in seen] == [FIRST, AGAIN]


def test_a_filtered_list_forgets_nothing(memory: AlertMemory) -> None:
    memory.observe([alert("a", FIRST), alert("b", FIRST)], FIRST, forget=True)
    later = FIRST + timedelta(minutes=FORGET_MINUTES + 1)
    memory.observe([alert("a", FIRST)], later)
    (seen,) = memory.observe([alert("b", AGAIN)], NOW)
    assert seen.since == FIRST


def test_the_moment_of_an_event_wins_and_an_alert_without_start_is_left_alone(
    memory: AlertMemory,
) -> None:
    moment = NOW - timedelta(days=2)
    memory.observe([alert("a", FIRST)], FIRST)
    with_event, without_start = memory.observe(
        [alert("a", AGAIN, occurred=str(moment.timestamp())), alert("c", None)], NOW
    )
    assert with_event.since == moment
    assert without_start.since is None


def test_the_page_shows_the_first_beginning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = {
        **base_env(tmp_path),
        "MONITORING_CONFIG_DIR": str(tmp_path / "monitoring"),
        "MONITORING_PROMETHEUS_URL": "http://127.0.0.1:1",
        "MONITORING_ALERTMANAGER_URL": "http://127.0.0.1:1",
        "MONITORING_SCRAPE_URL": "http://127.0.0.1:1/api/v1/monitoring/metrics",
    }
    current = [alert("a", FIRST)]
    monkeypatch.setattr(AlertmanagerClient, "alerts", lambda self: list(current))
    monkeypatch.setattr(AlertmanagerClient, "silences", lambda self: [])
    with TestClient(create_app(load_settings(env), start_scheduler=False)) as client:
        login(client)
        assert "im Alertmanager neu seit" not in client.get("/monitoring/").text
        current[:] = [alert("a", AGAIN)]
        page = client.get("/monitoring/").text
    assert "im Alertmanager neu seit" in page
    assert FIRST.astimezone().strftime("%Y") in page


def test_only_event_alerts_offer_to_be_cleared(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = {
        **base_env(tmp_path),
        "MONITORING_CONFIG_DIR": str(tmp_path / "monitoring"),
        "MONITORING_PROMETHEUS_URL": "http://127.0.0.1:1",
        "MONITORING_ALERTMANAGER_URL": "http://127.0.0.1:1",
        "MONITORING_SCRAPE_URL": "http://127.0.0.1:1/api/v1/monitoring/metrics",
    }

    def named(fingerprint: str, name: str, **labels: str) -> Alert:
        return Alert(
            fingerprint=fingerprint,
            labels={"alertname": name, "severity": "warning", "server": "web01", **labels},
            annotations={"summary": name},
            starts_at=AGAIN,
            state="active",
            silenced_by=(),
            inhibited_by=(),
        )

    current = [named("a", "LaufwerkFastVoll", server_id="7")]
    monkeypatch.setattr(AlertmanagerClient, "alerts", lambda self: list(current))
    monkeypatch.setattr(AlertmanagerClient, "silences", lambda self: [])
    with TestClient(create_app(load_settings(env), start_scheduler=False)) as client:
        login(client)
        assert "Als geklärt markieren" not in client.get("/monitoring/").text.split("<tbody>")[1]
        current[:] = [
            named("b", "UnerwarteterNeustart", server_id="7"),
            named("c", "GeplanteAufgabeFehlgeschlagen", server_id="7", task="\\Sicherung"),
        ]
        page = client.get("/monitoring/").text
    assert page.count('action="/systems/systems/7/clear"') == 2
    assert 'name="kind" value="restart"' in page
    assert 'name="kind" value="task"' in page
    assert 'name="name" value="\\Sicherung"' in page
