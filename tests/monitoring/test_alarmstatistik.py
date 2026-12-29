"""Monitoring: Verlauf der Alarme und die Seite „Alarmstatistik“."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import load_settings
from infraportal.db import Database, to_db_timestamp
from infraportal.monitoring.alerthistory import (
    BY_ALERT,
    BY_TARGET,
    KEEP_DAYS,
    AlertHistory,
    AlertStatistics,
    Entry,
    ranking,
    span_text,
)
from infraportal.monitoring.alertmanager import Alert, Silence
from infraportal.monitoring.alertmemory import AlertMemory, _tick
from infraportal.monitoring.rules import TEST_ALERT, WATCHDOG
from infraportal.repository import ROLE_USER, ROLE_VIEWER, Repository
from infraportal.web import create_app

from ..conftest import base_env, login

NOW = datetime.now(UTC).replace(microsecond=0)
START = NOW - timedelta(days=2)
OTHER = "Anderes-Passwort-123!"


def minute(number: int) -> datetime:
    return START + timedelta(minutes=number)


def alert(
    fingerprint: str = "a",
    starts_at: datetime = START,
    *,
    name: str = "LaufwerkFastVoll",
    silenced_by: tuple[str, ...] = (),
    inhibited_by: tuple[str, ...] = (),
    state: str = "active",
    **labels: str,
) -> Alert:
    return Alert(
        fingerprint=fingerprint,
        labels={"alertname": name, "severity": "warning", "server": "db01", **labels},
        annotations={},
        starts_at=starts_at,
        state=state,
        silenced_by=silenced_by,
        inhibited_by=inhibited_by,
    )


def silence(key: str, *matchers: tuple[str, str, bool]) -> Silence:
    return Silence(key, matchers, START, NOW, "admin", "Grund", "active")


SILENCES = [
    silence("wartung", ("server", "db01", False)),
    silence("quittiert", ("alertname", "LaufwerkFastVoll", False), ("server", "db01", False)),
]


@pytest.fixture
def database(tmp_path: Path) -> Database:
    database = Database(tmp_path / "portal.sqlite3")
    database.migrate()
    return database


@pytest.fixture
def history(database: Database) -> AlertHistory:
    return AlertHistory(database, lambda: SILENCES)


def entries(database: Database) -> list[Entry]:
    found = AlertStatistics(database).entries(START - timedelta(days=1))
    return sorted(found, key=lambda e: e.started_at)


# --- Aufzeichnen -------------------------------------------------------------------------------


def test_an_alert_gets_one_row_from_beginning_to_end(
    database: Database, history: AlertHistory
) -> None:
    for number in range(4):
        history.observe([alert()], minute(number))
    (entry,) = entries(database)
    assert (entry.alertname, entry.target_kind, entry.target) == (
        "LaufwerkFastVoll",
        "server",
        "db01",
    )
    assert entry.open
    history.observe([], minute(4))
    assert entries(database)[0].open  # eine kurze Lücke beendet nichts
    history.observe([], minute(9))
    (entry,) = entries(database)
    assert not entry.open
    assert entry.ended_at - entry.started_at == timedelta(minutes=3)


def test_a_restart_does_not_split_an_alert(database: Database, history: AlertHistory) -> None:
    history.observe([alert()], minute(0))
    # Neustart des Bündels: kurz weg, danach mit neuem Beginn wieder da.
    history.observe([], minute(2))
    history.observe([alert(starts_at=minute(4))], minute(4))
    # Neustart des Portals: lange kein Lauf, der Alertmanager kennt den Alarm noch von früher.
    history.observe([alert(starts_at=minute(4))], minute(90))
    (entry,) = entries(database)
    assert entry.started_at == START
    assert entry.open


def test_flapping_counts_every_time(database: Database, history: AlertHistory) -> None:
    for begin in (0, 40, 80):
        history.observe([alert(starts_at=minute(begin))], minute(begin))
        history.observe([alert(starts_at=minute(begin))], minute(begin + 2))
        history.observe([], minute(begin + 10))
    # Ohne Lauf dazwischen: Der neue Beginn liegt nach dem letzten Stand, also ein neuer Alarm.
    history.observe([alert(starts_at=minute(120))], minute(120))
    history.observe([alert(starts_at=minute(170))], minute(170))
    assert [e.started_at for e in entries(database)] == [minute(m) for m in (0, 40, 80, 120, 170)]


def test_an_alert_inside_a_maintenance_does_not_count(
    database: Database, history: AlertHistory
) -> None:
    history.observe([alert(silenced_by=("wartung",), state="suppressed")], minute(0))
    assert entries(database) == []
    history.observe([], minute(10))
    with database.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM alert_history").fetchone()[0] == 0


def test_an_alert_that_outlives_the_maintenance_counts_in_full(
    database: Database, history: AlertHistory
) -> None:
    history.observe([alert(silenced_by=("wartung",), state="suppressed")], minute(0))
    history.observe([alert()], minute(3))
    history.observe([alert(silenced_by=("wartung",), state="suppressed")], minute(5))
    (entry,) = entries(database)
    assert entry.started_at == START


def test_an_acknowledged_alert_counts_and_nothing_names_a_person(
    database: Database, history: AlertHistory
) -> None:
    history.observe([alert(silenced_by=("quittiert",), state="suppressed")], minute(0))
    assert len(entries(database)) == 1
    with database.connect() as conn:
        columns = {r["name"] for r in conn.execute("PRAGMA table_info(alert_history)")}
        assert "admin" not in str([tuple(r) for r in conn.execute("SELECT * FROM alert_history")])
    assert not columns & {"actor", "user", "username", "claimed_by", "silenced_by", "created_by"}


@pytest.mark.parametrize(
    "hidden",
    [
        alert(inhibited_by=("x",), state="suppressed"),
        alert(state="unprocessed"),
        alert(name=WATCHDOG),
        alert(name=TEST_ALERT),
    ],
)
def test_what_reported_nothing_itself_does_not_count(
    database: Database, history: AlertHistory, hidden: Alert
) -> None:
    history.observe([hidden], minute(0))
    assert entries(database) == []


def test_silences_are_only_read_when_an_alert_has_one(database: Database) -> None:
    asked: list[int] = []

    def silences() -> list[Silence]:
        asked.append(1)
        return SILENCES

    history = AlertHistory(database, silences)
    history.observe([alert()], minute(0))
    assert asked == []
    history.observe([alert(silenced_by=("quittiert",))], minute(1))
    assert asked == [1]


def test_old_rows_are_removed(database: Database, history: AlertHistory) -> None:
    history.observe([alert("alt"), alert("offen", server="web01")], minute(0))
    history.observe([alert("offen", server="web01")], minute(10))
    later = minute(10) + timedelta(days=KEEP_DAYS, hours=1)
    history.observe([alert("offen", server="web01")], later)
    with database.connect() as conn:
        rows = conn.execute("SELECT target, ended_at FROM alert_history").fetchall()
    assert [(r["target"], r["ended_at"]) for r in rows] == [("web01", None)]


def test_the_periodic_run_feeds_the_history(database: Database, history: AlertHistory) -> None:
    assert _tick(AlertMemory(database), lambda: [alert(starts_at=NOW)], history) == 1
    assert len(entries(database)) == 1


# --- Auswerten ---------------------------------------------------------------------------------


def entry(name: str, target: str, begin: int, minutes: int, *, open: bool = False) -> Entry:
    started = minute(begin)
    ended = started + timedelta(minutes=minutes)
    return Entry(name, "warning", "server" if target else "", target, started, ended, open)


def test_ranking_counts_sums_and_takes_the_median() -> None:
    data = [
        entry("A", "db01", 0, 10),
        entry("A", "db01", 100, 20),
        entry("A", "web01", 200, 300, open=True),
        entry("B", "db01", 0, 1000),
        entry("C", "", 0, 5),
    ]
    rows = ranking(data, START, BY_ALERT, "count")
    assert [r.name for r in rows] == ["A", "B", "C"]
    first = rows[0]
    assert (first.count, first.open, first.others, first.main) == (3, 1, 2, "db01")
    assert first.total == timedelta(minutes=330)
    assert first.typical == timedelta(minutes=20)
    assert [r.name for r in ranking(data, START, BY_ALERT, "total")] == ["B", "A", "C"]
    # Ein Alarm ohne Ziel steht nur unter den Alarmarten.
    targets = ranking(data, START, BY_TARGET, "count")
    assert [(r.name, r.count, r.others, r.main) for r in targets] == [
        ("db01", 3, 2, "A"),
        ("web01", 1, 1, "A"),
    ]


def test_total_counts_only_the_part_inside_the_period() -> None:
    (row,) = ranking([entry("A", "db01", 0, 60)], minute(45), BY_ALERT, "count")
    assert row.total == timedelta(minutes=15)
    assert row.typical == timedelta(minutes=60)


@pytest.mark.parametrize(
    ("minutes", "text"),
    [(0, "unter 1 min"), (45, "45 min"), (185, "3 h 05 min"), (3120, "2 Tage 4 h")],
)
def test_span_text(minutes: int, text: str) -> None:
    assert span_text(timedelta(minutes=minutes)) == text


# --- Seite, CSV und Rechte ---------------------------------------------------------------------


@pytest.fixture
def portal(tmp_path: Path):
    env = {
        **base_env(tmp_path),
        "MONITORING_CONFIG_DIR": str(tmp_path / "monitoring"),
        "MONITORING_PROMETHEUS_URL": "http://127.0.0.1:1",
        "MONITORING_ALERTMANAGER_URL": "http://127.0.0.1:1",
        "MONITORING_SCRAPE_URL": "http://127.0.0.1:1/api/v1/monitoring/metrics",
    }
    settings = load_settings(env)
    with TestClient(create_app(settings, start_scheduler=False)) as client:
        yield client, Database(settings.database_path)


def fill(database: Database) -> None:
    with database.transaction() as conn:
        for index, (name, severity, target, team, days) in enumerate(
            (
                ("LaufwerkFastVoll", "warning", "db01", "Team A", 1),
                ("LaufwerkFastVoll", "warning", "db01", "Team A", 3),
                ("ServerNichtErreichbar", "critical", "web01", "Netz", 2),
                ("HeartbeatVeraltet", "warning", "alt01", "Team A", 20),
                ("OhneTeam", "warning", "frei01", "", 1),
            )
        ):
            began = NOW - timedelta(days=days)
            conn.execute(
                "INSERT INTO alert_history (fingerprint, alertname, severity, target_kind, target,"
                " team, started_at, last_seen, ended_at, reported)"
                " VALUES (?, ?, ?, 'server', ?, ?, ?, ?, ?, 1)",
                (
                    str(index),
                    name,
                    severity,
                    target,
                    team,
                    to_db_timestamp(began),
                    to_db_timestamp(began + timedelta(hours=1)),
                    to_db_timestamp(began + timedelta(hours=1)),
                ),
            )


def test_page_filters_by_period_and_severity(portal) -> None:
    client, database = portal
    login(client)
    assert "gab es keinen Alarm" in client.get("/monitoring/statistics").text
    fill(database)
    page = client.get("/monitoring/statistics?days=7").text
    assert "Was meldet am meisten?" in page
    assert '<td class="break" data-label="Alarmart">LaufwerkFastVoll</td>' in page
    assert "alt01" not in page
    assert "alt01" in client.get("/monitoring/statistics?days=30").text
    page = client.get("/monitoring/statistics?days=7&severity=critical").text
    assert "web01" in page
    assert "LaufwerkFastVoll" not in page
    # Unbekannte Werte fallen auf die Vorgabe zurück.
    assert client.get("/monitoring/statistics?days=999&severity=x&sort=y").status_code == 200


def test_csv_holds_both_rankings(portal) -> None:
    client, database = portal
    login(client)
    fill(database)
    reply = client.get("/monitoring/statistics.csv?by=alert&days=7")
    assert reply.headers["content-type"].startswith("text/csv")
    lines = reply.text.lstrip(chr(0xFEFF)).splitlines()
    assert lines[0].startswith("Alarmart;Alarme;")
    assert lines[1] == "LaufwerkFastVoll;2;120;60;0;1;db01"
    lines = client.get("/monitoring/statistics.csv?by=target&days=7").text.splitlines()
    assert lines[1] == "db01;2;120;60;0;1;LaufwerkFastVoll"


def test_restricted_user_sees_only_his_team(portal) -> None:
    client, database = portal
    login(client)
    fill(database)
    repository = Repository(database)
    repository.create_user("eingeschraenkt", OTHER, ROLE_USER, apps=["monitoring"])
    repository.set_teams("eingeschraenkt", ("Team A",), restricted=True)
    repository.create_user("liest", OTHER, ROLE_VIEWER, apps=["monitoring"])
    client.cookies.clear()
    assert login(client, "eingeschraenkt", OTHER).status_code == 303
    for path in ("/monitoring/statistics?days=7", "/monitoring/statistics.csv?by=target&days=7"):
        text = client.get(path).text
        assert "db01" in text
        assert "web01" not in text
        assert "frei01" not in text
    client.cookies.clear()
    assert login(client, "liest", OTHER).status_code == 303
    text = client.get("/monitoring/statistics?days=7").text
    assert "web01" in text
    assert "frei01" in text
