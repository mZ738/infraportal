"""Verlauf je Job: Tageswerte ohne doppeltes Zählen, Aufbewahrung, Ranglisten, Seite und Rechte."""

from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from infraportal import teamscope
from infraportal.automic.charts import axis_label, both_widths, duration_chart, step_for
from infraportal.automic.client import RawRun, parse_run
from infraportal.automic.history import (
    KEEP_DAY_VALUES,
    HistoryStore,
    JobDay,
    Quota,
    slower,
)
from infraportal.automic.jobs import JobStore
from infraportal.automic.repository import AutomicRepository
from infraportal.automic.sync import AutomicSync
from infraportal.db import _MIGRATIONS, Database, _split_statements, utc_now
from infraportal.repository import ROLE_VIEWER
from infraportal.teams import TeamRule

from ..conftest import login
from .fake import NOW, SETTINGS, FakeAutomic, row
from .test_web import as_user, configured  # noqa: F401 - configured ist ein Fixture

TYPES = ("JOBS", "JOBP", "JSCH")
PAGE = "/automic/jobs/verlauf?name="


@pytest.fixture
def database(tmp_path: Path) -> Database:
    found = Database(tmp_path / "portal.sqlite3")
    found.migrate()
    return found


def lasting(run_id: int, activation: datetime, seconds: int = 300, **extra) -> RawRun:
    found = row(run_id, activation=activation, end=activation + timedelta(seconds=seconds), **extra)
    return parse_run({**found, "runtime": seconds})


def stored(database: Database, runs: list[RawRun], store: HistoryStore | None = None) -> None:
    AutomicRepository(database).store(runs, now=NOW)
    (store or HistoryStore(database)).record(runs, TYPES)


def test_reading_the_same_runs_again_counts_nothing_twice(database: Database) -> None:
    runs = [
        lasting(1, NOW - timedelta(hours=3), 100),
        lasting(2, NOW - timedelta(hours=2), 200),
        # Gescheitert nach 5 s: zählt als Fehler, nicht in die Laufzeit.
        lasting(3, NOW - timedelta(hours=1), 5, status=1800),
    ]
    for _ in range(3):
        stored(database, runs)
    store = HistoryStore(database)
    assert store.days("JOBS.BEISPIEL") == [JobDay(NOW.date(), 3, 2, 1, 150.0)]
    # Ein laufender Lauf zählt erst, wenn er beendet ist.
    running = parse_run(row(4, activation=NOW - timedelta(minutes=5), end=None, status=1550))
    stored(database, [running])
    assert store.days("JOBS.BEISPIEL")[0].runs == 3
    stored(database, [lasting(4, NOW - timedelta(minutes=5), 600)])
    assert store.days("JOBS.BEISPIEL") == [JobDay(NOW.date(), 4, 3, 1, 200.0)]


def test_two_fetches_with_overlap_through_the_sync(database: Database) -> None:
    fake = FakeAutomic(runs=[row(1, activation=NOW - timedelta(hours=2)), row(2, type="REPORT")])
    sync = AutomicSync(database, SETTINGS, transport=fake)
    assert sync.run(NOW)[0]
    fake.runs.append(row(3, activation=NOW, status=1800))
    later = NOW + timedelta(minutes=10)
    assert sync.run(later)[0]
    assert sync.run(later + timedelta(minutes=5))[0]
    (day,) = sync.history.days("JOBS.BEISPIEL")
    assert (day.runs, day.ok, day.failed) == (2, 1, 1)


def test_the_first_record_takes_over_what_is_stored(database: Database) -> None:
    old = [lasting(n, NOW - timedelta(days=n)) for n in range(1, 11)]
    AutomicRepository(database).store(old, now=NOW)
    # Der erste Abruf nach dem Update liest nur die jüngsten Läufe.
    HistoryStore(database).record(old[:1], TYPES)
    assert len(HistoryStore(database).days("JOBS.BEISPIEL")) == 10


def test_the_day_is_the_one_of_the_portal(database: Database) -> None:
    store = HistoryStore(database, zone=ZoneInfo("Europe/Berlin"))
    late = datetime(2026, 12, 2, 23, 30, tzinfo=UTC)  # 0:30 Uhr am 3. Dezember in Berlin
    stored(database, [lasting(1, late), lasting(2, late - timedelta(hours=1))], store)
    assert [(d.day.day, d.runs) for d in store.days("JOBS.BEISPIEL")] == [(2, 1), (3, 1)]


def test_a_partly_purged_day_keeps_its_values(database: Database) -> None:
    morning = datetime(2026, 12, 1, 1, 0, tzinfo=UTC)
    runs = [lasting(n + 1, morning + timedelta(hours=n)) for n in range(6)]
    stored(database, runs)
    AutomicRepository(database).purge(morning + timedelta(hours=4))
    HistoryStore(database).record(runs[5:], TYPES)
    assert HistoryStore(database).days("JOBS.BEISPIEL")[0].runs == 6


def test_retention_is_limited(database: Database) -> None:
    store = HistoryStore(database)
    stored(database, [lasting(1, NOW), lasting(2, NOW - timedelta(days=KEEP_DAY_VALUES + 1))])
    assert store.purge(NOW, 365) == 0  # nie kürzer als die Läufe selbst
    assert store.purge(NOW, 30) == 1
    assert [day.day for day in store.days("JOBS.BEISPIEL")] == [NOW.date()]


def test_deleting_the_job_removes_its_days_for_good(database: Database) -> None:
    runs = [
        lasting(1, NOW - timedelta(hours=1)),
        lasting(2, NOW - timedelta(hours=1), name="JOBS.X"),
    ]
    stored(database, runs)
    assert JobStore(database).delete("JOBS.BEISPIEL", now=NOW) == 1
    assert HistoryStore(database).days("JOBS.BEISPIEL") == []
    # Der nächste Abruf liest denselben Lauf noch einmal.
    stored(database, runs)
    assert HistoryStore(database).days("JOBS.BEISPIEL") == []
    assert len(HistoryStore(database).days("JOBS.X")) == 1


def test_most_failing_ranks_by_count_then_quota(database: Database) -> None:
    runs, number = [], 0
    for name, good, bad in (("JOBS.A", 1, 3), ("JOBS.B", 9, 3), ("JOBS.C", 5, 0), ("JOBS.D", 0, 1)):
        for status in [1900] * good + [1800] * bad:
            number += 1
            runs.append(lasting(number, NOW - timedelta(minutes=number), name=name, status=status))
    # Außerhalb des Zeitraums und von einem anderen Typ.
    runs.append(lasting(900, NOW - timedelta(days=20), name="JOBS.C", status=1800))
    runs.append(lasting(901, NOW, name="JSCH.Z", type="JSCH", status=1800))
    stored(database, runs)
    store = HistoryStore(database)
    found = store.most_failing(("JOBS",), NOW.date() - timedelta(days=6), 10)
    assert [(item.name, item.quota.failed) for item in found] == [
        ("JOBS.A", 3),
        ("JOBS.B", 3),
        ("JOBS.D", 1),
    ]
    assert found[0].quota.text == "25 %"
    assert found[0].last_day == NOW.date()
    assert store.most_failing((), NOW.date(), 10) == []
    assert len(store.most_failing(("JOBS",), NOW.date() - timedelta(days=30), 2)) == 2


@pytest.mark.parametrize(
    ("good", "bad", "text"),
    [(0, 0, "—"), (3, 0, "100 %"), (9999, 1, "99,9 %"), (2, 1, "66,6 %"), (0, 4, "0 %")],
)
def test_the_quota_never_rounds_up_to_100(good: int, bad: int, text: str) -> None:
    assert Quota(good, bad).text == text


def series(before: float, recent: float, *, recent_days: int = 5) -> list[tuple[date, float]]:
    today = NOW.date()
    return [
        *((today - timedelta(days=20 + n), before) for n in range(6)),
        *((today - timedelta(days=n), recent) for n in range(recent_days)),
    ]


@pytest.mark.parametrize(
    ("values", "percent"),
    [
        (series(600, 900), 50),
        (series(600, 700), None),  # unter 20 %
        (series(20, 60), None),  # unter einer Minute
        (series(600, 900, recent_days=2), None),  # zu wenige Tage
        (series(900, 600), None),
        (series(0, 90), 0),
    ],
)
def test_slower(values: list[tuple[date, float]], percent: int | None) -> None:
    found = slower("JOBS.A", values, NOW.date())
    assert (found.percent if found else None) == percent


def test_getting_slower_from_the_stored_days(database: Database) -> None:
    runs = []
    for index, name in enumerate(("JOBS.SCHNECKE", "JOBS.GLEICH", "JSCH.PLAN")):
        for day in range(40):
            seconds = 1200 if day < 14 and name != "JOBS.GLEICH" else 600
            kind = name.partition(".")[0]
            moment = NOW - timedelta(days=day)
            runs.append(lasting(1000 * index + day + 1, moment, seconds, name=name, type=kind))
            # Ein Fehllauf, der ewig lief, ändert nichts.
            runs.append(
                lasting(1000 * index + day + 501, moment, 90000, name=name, type=kind, status=1800)
            )
    stored(database, runs)
    (found,) = HistoryStore(database).getting_slower(TYPES, NOW.date(), 10)
    assert (found.name, found.before, found.recent, found.percent) == (
        "JOBS.SCHNECKE",
        600,
        1200,
        100,
    )


def test_axis_steps_and_labels() -> None:
    assert [axis_label(v) for v in (0, 45, 90, 600, 5400, 10800, 86400, 129600, 172800)] == [
        "0 s",
        "45 s",
        "1:30 min",
        "10 min",
        "1:30 h",
        "3 h",
        "1 Tag",
        "36 h",
        "2 Tage",
    ]
    for highest in (1, 7, 61, 3599, 40000, 86400 * 9 + 5):
        assert highest / step_for(highest) <= 4


def test_the_line_needs_two_points_and_starts_at_zero() -> None:
    points = [(NOW, 60.0, "a"), (NOW + timedelta(hours=1), 120.0, "b")]
    assert duration_chart(points[:1], UTC) is None
    assert both_widths([], UTC) == []
    chart = duration_chart(points, ZoneInfo("Europe/Berlin"), usual=90)
    assert chart is not None
    assert chart.y_ticks[0].label == "0 s"
    assert chart.y_ticks[0].at == chart.bottom
    assert chart.dots[0][:2] == (chart.LEFT, (chart.bottom + chart.dots[1][1]) / 2)
    assert chart.x_ticks[0].label == "03.12. 13:00"
    assert chart.usual is not None
    # Gleichzeitige und gleich lange Läufe teilen nicht durch null.
    assert duration_chart([(NOW, 0.0, ""), (NOW, 0.0, "")], UTC) is not None


def fill_history(settings) -> None:
    database, now = Database(settings.database_path), utc_now()
    runs = [lasting(n, now - timedelta(days=n % 20, minutes=n), 600 + n) for n in range(1, 41)]
    runs.append(lasting(99, now - timedelta(minutes=2), 7, status=1800, status_text="ENDED_NOT_OK"))
    stored(database, runs)


def test_the_page_of_a_job(configured) -> None:  # noqa: F811
    client, settings = configured
    fill_history(settings)
    as_user(client, settings, "leser", ROLE_VIEWER)
    page = client.get(PAGE + "JOBS.BEISPIEL").text
    assert page.count("<svg class=") >= 4
    assert "run-chart-narrow" in page
    assert "97,5 %" in page
    assert "(1 von 41 gescheitert)" in page
    assert 'href="/automic/runs/99"' in page
    assert "Job löschen" not in page
    assert "NaN" not in page
    assert not re.search(r"<[^>]+ style=", page)
    # Wege hierher.
    assert "/automic/jobs/verlauf?name=JOBS.BEISPIEL" in client.get("/automic/jobs").text
    assert "/automic/jobs/verlauf?name=JOBS.BEISPIEL" in client.get("/automic/runs/99").text
    ranking = client.get("/automic/ranglisten?tage=7").text
    assert "Fehlläufen in 7 Tagen" in ranking
    assert "/automic/jobs/verlauf?name=JOBS.BEISPIEL" in ranking
    assert "Fehlläufen in 30 Tagen" in client.get("/automic/ranglisten?tage=abc").text


def test_unknown_names_and_odd_characters(configured) -> None:  # noqa: F811
    client, settings = configured
    odd = 'JOBS.A/B&C <x> "ü"'
    stored(Database(settings.database_path), [lasting(1, utc_now(), name=odd)])
    assert login(client).status_code == 303
    assert client.get(PAGE).status_code == 404
    assert client.get(PAGE + "JOBS.UNBEKANNT").status_code == 404
    link = re.search(
        r'href="(/automic/jobs/verlauf\?name=[^"]+)"', client.get("/automic/jobs").text
    )
    assert link is not None
    page = client.get(link.group(1))
    assert page.status_code == 200
    assert "<x>" not in page.text
    assert "Für eine Linie braucht es" in page.text


def test_only_own_teams_see_history_and_rankings(database: Database) -> None:
    stored(
        database,
        [
            lasting(1, NOW, name="JOBS.FI.A", status=1800),
            lasting(2, NOW, name="JOBS.HR.B", status=1800),
        ],
    )
    store = HistoryStore(database)
    teamscope.configure(automic_rules=(TeamRule("JOBS.FI.*", "Finanzen"),))
    try:
        with teamscope.restricted(["Finanzen"]):
            assert store.days("JOBS.HR.B") == []
            assert len(store.days("JOBS.FI.A")) == 1
            found = store.most_failing(TYPES, NOW.date(), 10)
            assert [item.name for item in found] == ["JOBS.FI.A"]
    finally:
        teamscope.configure()


def test_the_migration_keeps_the_stored_runs(tmp_path: Path) -> None:
    path = tmp_path / "alt.sqlite3"
    number = next(i for i, s in enumerate(_MIGRATIONS, start=1) if "automic_job_days (" in s)
    database = Database(path)
    database.migrate()
    AutomicRepository(database).store([lasting(1, NOW)], now=NOW)
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("DROP TABLE automic_job_days")
        for _ in range(2):  # wiederholbar
            for statement in _split_statements(_MIGRATIONS[number - 1]):
                conn.execute(statement)
        assert conn.execute("SELECT COUNT(*) FROM automic_runs").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM automic_job_days").fetchone()[0] == 0
