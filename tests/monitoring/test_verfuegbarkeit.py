"""Seit 3.11.0 (Heartbeat Stufe 4): Verfügbarkeitsbericht je Server und Monat."""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.request
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from infraportal.config import load_settings
from infraportal.db import Database
from infraportal.monitoring import metrics
from infraportal.monitoring.alertmanager import BundleError, Silence
from infraportal.monitoring.availability import (
    LOOKBACK_DAYS,
    AvailabilityRepository,
    Window,
    collect_day,
    day_bounds,
    maintenance_window,
    prometheus_range,
    run_due,
)
from infraportal.monitoring.web.availability import percent_text
from infraportal.systems.report_parse import parse_report
from infraportal.systems.repositories import SystemRepository

from ..conftest import base_env, login, make_client

BERLIN = ZoneInfo("Europe/Berlin")
DAY = date(2026, 11, 24)
START, END = day_bounds(DAY, BERLIN)


def silence(matchers, start=START, end=END, key="s1") -> Silence:
    return Silence(key, tuple(matchers), start, end, "admin", "Wartung", "active")


def _system(database: Database, name: str = "web01.example.test") -> int:
    report = parse_report(
        {"name": name, "fqdn": name, "os": {"family": "windows", "name": "Test"}, "software": []}
    )
    return SystemRepository(database).store_report(report).system_id


@pytest.fixture
def database(tmp_path: Path) -> Database:
    database = Database(tmp_path / "portal.sqlite3")
    database.migrate()
    return database


def series(system_id: int, values: dict[int, str]) -> dict:
    first = int(START.timestamp())
    return {
        "metric": {"server_id": str(system_id)},
        "values": [[first + 60 * n, value] for n, value in values.items()],
    }


def test_only_a_silence_of_one_server_is_maintenance() -> None:
    assert maintenance_window(silence([("server", "a", False)])) == Window("a", START, END)
    assert maintenance_window(silence([("server", "a", True)])) is None
    assert maintenance_window(silence([("alertname", "X", False)])) is None
    both = [("server", "a", False), ("alertname", "X", False)]
    assert maintenance_window(silence(both)) is None
    assert maintenance_window(silence([("server", "a", False)], END, START)) is None


def test_days_follow_the_local_calendar() -> None:
    assert timedelta(hours=24) == (END - START)
    long_start, long_end = day_bounds(date(2026, 10, 25), BERLIN)
    assert long_end.timestamp() - long_start.timestamp() == 25 * 3600
    short_start, short_end = day_bounds(date(2026, 3, 29), BERLIN)
    assert short_end.timestamp() - short_start.timestamp() == 23 * 3600


def test_both_ways_are_merged_per_minute() -> None:
    seen = []

    def query(expression: str, start: int, end: int) -> list[dict]:
        seen.append((start, end))
        if expression.startswith("portal_"):
            return [series(7, {0: "1", 2: "0"})]
        return [series(7, {0: "0", 1: "1"}), {"metric": {}, "values": [[1, "1"]]}]

    found = collect_day(query, START, END)
    assert list(found) == [7]
    assert list(found[7].values()) == [True, True, False]
    assert seen[0] == (int(START.timestamp()), int(END.timestamp()) - 60)


def test_maintenance_minutes_do_not_count(database: Database) -> None:
    system_id = _system(database)
    repository = AvailabilityRepository(database)
    # 10 Minuten: 0-4 erreichbar, 5-9 nicht; Wartung deckt 5-7 ab.
    samples = collect_day(
        lambda expression, start, end: (
            []
            if expression.startswith("portal_")
            else [series(system_id, {n: "1" if n < 5 else "0" for n in range(10)})]
        ),
        START,
        END,
    )
    window = Window(
        "WEB01.example.test", START + timedelta(minutes=5), START + timedelta(minutes=8)
    )
    other = Window("andere.example.test", START, END)
    assert repository.store_day(DAY, samples, [window, other]) == 1
    row = repository.month("2026-11")[0]
    assert (row.samples, row.up, row.down, row.maintenance, row.days) == (7, 5, 2, 3, 1)
    assert row.percent == pytest.approx(100 * 5 / 7)
    # Noch einmal derselbe Tag: ersetzt, nicht addiert.
    repository.store_day(DAY, samples, [])
    assert repository.month("2026-11")[0].samples == 10
    SystemRepository(database).delete_system(system_id)
    assert repository.month("2026-11") == []


def test_a_server_only_in_maintenance_has_no_percentage(database: Database) -> None:
    system_id = _system(database)
    repository = AvailabilityRepository(database)
    minute = int(START.timestamp())
    repository.store_day(
        DAY,
        {system_id: {minute: False}, 9999: {minute: True}},
        [Window("web01.example.test", START, END)],
    )
    rows = repository.month("2026-11")
    assert [(r.server, r.percent, r.maintenance) for r in rows] == [("web01.example.test", None, 1)]


def test_maintenance_is_kept_after_the_alertmanager_forgets_it(database: Database) -> None:
    repository = AvailabilityRepository(database)
    middle = START + timedelta(hours=2)
    repository.mirror([silence([("server", "a", False)])])
    repository.mirror([])
    assert repository.windows(START, END) == [Window("a", START, END)]
    assert repository.in_maintenance_now(middle) == ["a"]
    assert repository.in_maintenance_now(END + timedelta(minutes=1)) == []
    # Vorzeitig aufgehoben: Das Ende rückt vor.
    repository.mirror([silence([("server", "a", False)], START, START + timedelta(hours=1))])
    assert repository.in_maintenance_now(middle) == []
    # Vor dem Beginn aufgehoben: keine Wartung.
    repository.mirror([silence([("server", "a", False)], START, START)])
    assert repository.windows(START, END) == []


def test_missing_days_are_caught_up_once_and_errors_leave_the_rest(database: Database) -> None:
    system_id = _system(database)
    repository = AvailabilityRepository(database)
    now = datetime(2026, 11, 25, 0, 10, tzinfo=BERLIN)
    calls = []

    def query(expression: str, start: int, end: int) -> list[dict]:
        calls.append(start)
        if len(calls) > 4:
            raise BundleError("Prometheus nicht erreichbar")
        return []

    with pytest.raises(BundleError):
        run_due(repository, query, BERLIN, now=now)
    # Zwei Tage (je zwei Abfragen) sind fertig; zehn nach zwölf zählt der 24. noch als laufend.
    today = date(2026, 11, 24)
    assert len(repository.missing_days(today)) == LOOKBACK_DAYS - 2

    def good(expression: str, start: int, end: int) -> list[dict]:
        return [{"metric": {"server_id": str(system_id)}, "values": [[start, "1"]]}]

    later = datetime(2026, 11, 25, 1, 0, tzinfo=BERLIN)
    assert run_due(repository, good, BERLIN, now=later) == LOOKBACK_DAYS - 1
    assert run_due(repository, good, BERLIN, now=later) == 0
    assert repository.missing_days(DAY + timedelta(days=1)) == []
    assert repository.months() == ["2026-11", "2026-10"]


def test_prometheus_errors_carry_no_raw_text(monkeypatch: pytest.MonkeyPatch) -> None:
    query = prometheus_range("http://prometheus:9090", {"Authorization": "Basic geheim"})

    # Seit 3.71.0 ruft der Abruf über einen eigenen Opener (ohne Weiterleitung).
    def opener(call):
        return lambda *_: SimpleNamespace(open=call)

    def answer(raw: bytes):
        return opener(lambda request, timeout: io.BytesIO(raw))

    good = {"status": "success", "data": {"result": [{"metric": {}, "values": []}]}}
    monkeypatch.setattr(urllib.request, "build_opener", answer(json.dumps(good).encode()))
    assert query("x", 0, 60) == [{"metric": {}, "values": []}]
    for raw in (b"kein json", b'{"status": "error", "error": "geheim"}'):
        monkeypatch.setattr(urllib.request, "build_opener", answer(raw))
        with pytest.raises(BundleError) as caught:
            query("x", 0, 60)
        assert "geheim" not in str(caught.value)

    def refuse(request, timeout):
        raise urllib.error.URLError("geheim")

    monkeypatch.setattr(urllib.request, "build_opener", opener(refuse))
    with pytest.raises(BundleError) as caught:
        query("x", 0, 60)
    assert "geheim" not in str(caught.value)


def test_percentages_never_round_an_outage_away() -> None:
    assert percent_text(None) == "—"
    assert percent_text(100.0) == "100,00"
    assert percent_text(99.999) == "99,99"


def test_metric_names_servers_in_maintenance() -> None:
    now = datetime(2026, 11, 24, tzinfo=UTC)
    text = metrics.collect(metrics.MetricSources(maintenance=lambda moment: ["a"]), now)
    assert 'portal_maintenance{server="a"} 1' in text
    assert "portal_maintenance" not in metrics.collect(metrics.MetricSources(), now)


def test_page_and_export(tmp_path: Path) -> None:
    settings = load_settings(base_env(tmp_path))
    database = Database(settings.database_path)
    database.migrate()
    with make_client(settings) as client:
        redirect = client.get("/monitoring/availability", follow_redirects=False)
        assert redirect.status_code == 303
        assert login(client).status_code == 303
        assert "Noch kein Tag berechnet" in client.get("/monitoring/availability").text
        system_id = _system(database)
        minute = int(START.timestamp())
        AvailabilityRepository(database).store_day(
            DAY, {system_id: {minute: True, minute + 60: False}}, []
        )
        # Ein unbekannter Monat fällt auf den neuesten zurück.
        for month in ("", "2026-11", "x", "2020-01"):
            page = client.get("/monitoring/availability", params={"month": month}).text
            assert "50,00 %" in page
            assert "web01.example.test" in page
        export = client.get("/monitoring/availability.csv?month=2026-11")
        assert export.headers["content-type"].startswith("text/csv")
        assert "50,00" in export.text
