"""Seit 3.66.0: Wartungsfenster (wiederkehrende Wartung) je Server."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from infraportal.config import load_settings
from infraportal.db import Database
from infraportal.monitoring.alertmanager import AlertmanagerClient, BundleError, Silence
from infraportal.monitoring.plans import (
    MAX_PLANS_PER_SERVER,
    Plan,
    PlanInput,
    PlanLimitError,
    PlanRepository,
    nth_weekday,
    parse_form,
    parse_minutes,
    patchday,
    schedule,
    withdraw,
)
from infraportal.repository import ROLE_USER, ROLE_VIEWER, Repository
from infraportal.systems.report_parse import parse_report
from infraportal.systems.repositories import SystemRepository
from infraportal.web import create_app

from ..conftest import base_env, csrf_from, login

BERLIN = ZoneInfo("Europe/Berlin")
OTHER = "Anderes-Passwort-123!"


def plan(**changes: object) -> Plan:
    values: dict = {
        "id": 1,
        "system_id": 1,
        "server": "web01.example.test",
        "rhythm": "daily",
        "start_time": time(22, 0),
        "minutes": 120,
        "valid_from": date(2026, 1, 1),
        "comment": "Updates",
        "created_by": "admin",
    }
    values.update(changes)
    return Plan(**values)


def days(p: Plan, first: date, last: date) -> list[date]:
    return list(p.occurrences(first, last))


# --- Termine ---------------------------------------------------------------------------------


def test_patchday_is_the_second_tuesday() -> None:
    assert patchday(2026, 12) == date(2026, 12, 8)
    assert patchday(2027, 1) == date(2027, 1, 12)
    assert patchday(2026, 9) == date(2026, 9, 8)


def test_nth_weekday_and_last() -> None:
    assert nth_weekday(2026, 12, 1, 0) == date(2026, 12, 7)
    assert nth_weekday(2026, 12, 5, 4) == date(2026, 12, 25)  # letzter Freitag
    assert nth_weekday(2026, 2, 5, 6) == date(2026, 2, 22)


def test_weekly_monthly_and_patchday_rhythms() -> None:
    weekly = plan(rhythm="weekly", weekdays=(0, 3))
    assert days(weekly, date(2026, 12, 14), date(2026, 12, 20)) == [
        date(2026, 12, 14),
        date(2026, 12, 17),
    ]
    monthly = plan(rhythm="monthly", nth=1, weekday=6)
    assert days(monthly, date(2026, 12, 1), date(2027, 1, 31)) == [
        date(2026, 12, 6),
        date(2027, 1, 3),
    ]
    # Patchday + 20 Tage fällt in den Folgemonat und wird trotzdem gefunden.
    late = plan(rhythm="patchday", offset_days=20)
    assert days(late, date(2027, 1, 25), date(2027, 2, 5)) == [date(2027, 2, 1)]
    assert days(late, date(2026, 12, 20), date(2027, 1, 5)) == [date(2026, 12, 28)]
    assert days(plan(rhythm="patchday"), date(2026, 12, 1), date(2026, 12, 31)) == [
        date(2026, 12, 8)
    ]


def test_validity_and_skips_limit_the_dates() -> None:
    p = plan(
        valid_from=date(2026, 12, 10),
        valid_until=date(2026, 12, 12),
        skips=frozenset({date(2026, 12, 11)}),
    )
    assert days(p, date(2026, 12, 1), date(2026, 12, 31)) == [
        date(2026, 12, 10),
        date(2026, 12, 12),
    ]
    upcoming = p.upcoming(BERLIN, now=datetime(2026, 12, 9, 12, tzinfo=UTC))
    assert [(d, skipped) for d, _, skipped in upcoming] == [
        (date(2026, 12, 10), False),
        (date(2026, 12, 11), True),
        (date(2026, 12, 12), False),
    ]


def test_window_is_local_time_and_real_duration_over_the_clock_change() -> None:
    p = plan(start_time=time(1, 0), minutes=240)
    start, end = p.window(date(2027, 3, 28), BERLIN)  # Umstellung auf Sommerzeit
    assert start == datetime(2027, 3, 28, 0, 0, tzinfo=UTC)
    assert end - start == timedelta(hours=4)
    winter, _ = p.window(date(2026, 12, 16), BERLIN)
    assert winter == datetime(2026, 12, 16, 0, 0, tzinfo=UTC)
    summer, _ = p.window(date(2027, 7, 1), BERLIN)
    assert summer == datetime(2027, 6, 30, 23, 0, tzinfo=UTC)


def test_describe() -> None:
    assert plan(rhythm="weekly", weekdays=(0, 2)).describe == "Wöchentlich Mo, Mi, 22:00, 2 h"
    assert (
        plan(rhythm="monthly", nth=5, weekday=5, minutes=90).describe
        == "Am letzten Samstag im Monat, 22:00, 1 h 30 min"
    )
    assert plan(rhythm="patchday", offset_days=1).describe == "Patchday + 1 Tag, 22:00, 2 h"
    assert plan(rhythm="patchday").describe == "Am Patchday, 22:00, 2 h"


# --- Formular --------------------------------------------------------------------------------


def test_duration_in_quarter_hours_up_to_a_day() -> None:
    assert parse_minutes("2:30") == 150
    assert parse_minutes("0:15") == 15
    assert parse_minutes("24:00") == 1440
    assert parse_minutes("1,5") == 90
    for bad in ("", "0:10", "0:00", "24:15", "abc", "1:7"):
        with pytest.raises(ValueError, match="Dauer"):
            parse_minutes(bad)


@pytest.mark.parametrize(
    ("changes", "weekdays", "field"),
    [
        ({"rhythm": "yearly"}, [], "rhythm"),
        ({"rhythm": "weekly"}, [], "weekdays"),
        ({"start_time": "22:10"}, [], "start_time"),
        ({"start_time": ""}, [], "start_time"),
        ({"duration": "25:00"}, [], "duration"),
        ({"valid_until": "2026-01-01"}, [], "valid_until"),
        ({"rhythm": "patchday", "offset_days": "28"}, [], "offset_days"),
        ({"rhythm": "monthly", "nth": "6"}, [], "nth"),
    ],
)
def test_form_errors_name_their_field(changes: dict, weekdays: list[str], field: str) -> None:
    fields = {
        "rhythm": "daily",
        "start_time": "22:00",
        "duration": "2:00",
        "valid_from": "2026-12-16",
        "valid_until": "",
        "nth": "1",
        "weekday": "0",
        "offset_days": "0",
        **changes,
    }
    with pytest.raises(ValueError, match=f"^{field}: "):
        parse_form(fields, weekdays)


# --- Einplanen im Alertmanager --------------------------------------------------------------


class FakeAlertmanager:
    def __init__(self) -> None:
        self.created: list[tuple[dict, datetime, float, str]] = []
        self.expired: list[str] = []
        self.fail = False

    def create_silence(
        self, matchers, *, hours, created_by, comment, starts_at=None, regex=()
    ) -> str:
        if self.fail:
            raise BundleError("Alertmanager nicht erreichbar")
        self.created.append((matchers, starts_at, hours, comment))
        return f"s{len(self.created)}"

    def silences(self) -> list[Silence]:
        return []

    def expire_silence(self, silence_id: str) -> None:
        self.expired.append(silence_id)


def _system(database: Database, name: str = "web01.example.test") -> int:
    report = parse_report(
        {"name": name, "fqdn": name, "os": {"family": "windows", "name": "Test"}, "software": []}
    )
    return SystemRepository(database).store_report(report).system_id


@pytest.fixture
def repo(tmp_path: Path) -> tuple[PlanRepository, int]:
    database = Database(tmp_path / "portal.sqlite3")
    database.migrate()
    return PlanRepository(database), _system(database)


def _input(**changes: object) -> PlanInput:
    values: dict = {
        "rhythm": "daily",
        "start_time": time(22, 0),
        "minutes": 120,
        "valid_from": date(2026, 12, 1),
        "comment": "Updates",
    }
    values.update(changes)
    return PlanInput(**values)


def test_schedule_creates_each_date_once_for_the_next_week(repo) -> None:
    plans, system_id = repo
    plan_id = plans.add(system_id, _input(), created_by="mmuster")
    am = FakeAlertmanager()
    now = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)
    client: AlertmanagerClient = am  # type: ignore[assignment]
    assert schedule(plans, client, BERLIN, now=now) == 7
    assert schedule(plans, client, BERLIN, now=now) == 0
    matchers, start, hours, comment = am.created[0]
    assert matchers == {"server": "web01.example.test"}
    assert start == datetime(2026, 12, 16, 21, 0, tzinfo=UTC)
    assert hours == 2
    assert comment == "Wartungsfenster: Updates"
    assert len(plans.tracked(plan_id)) == 7


def test_running_window_starts_now(repo) -> None:
    plans, system_id = repo
    plans.add(system_id, _input(), created_by="mmuster")
    am = FakeAlertmanager()
    now = datetime(2026, 12, 16, 21, 30, tzinfo=UTC)  # 22:30 Ortszeit, läuft bis 00:00
    schedule(plans, am, BERLIN, now=now)  # type: ignore[arg-type]
    _, start, hours, _ = am.created[0]
    assert start == now
    assert hours == pytest.approx(1.5)


def test_skip_and_withdraw(repo) -> None:
    plans, system_id = repo
    plan_id = plans.add(system_id, _input(), created_by="mmuster")
    am = FakeAlertmanager()
    now = datetime(2026, 12, 16, 21, 30, tzinfo=UTC)
    schedule(plans, am, BERLIN, now=now)  # type: ignore[arg-type]
    # Einen künftigen Tag aussetzen: dessen Stummschaltung geht, sie kommt nicht wieder.
    plans.skip(plan_id, date(2026, 12, 18), skipped=True)
    assert withdraw(plans, am, plan_id, now=now, day=date(2026, 12, 18)) == 1  # type: ignore[arg-type]
    assert schedule(plans, am, BERLIN, now=now) == 0  # type: ignore[arg-type]
    # Ändern/Löschen: künftige gehen, die laufende vom 16. bleibt.
    expired_before = len(am.expired)
    assert withdraw(plans, am, plan_id, now=now) == 6  # type: ignore[arg-type]
    assert len(am.expired) == expired_before + 6
    assert [t.day for t in plans.tracked(plan_id)] == [date(2026, 12, 16)]


def test_alertmanager_failure_stops_and_retries_later(repo) -> None:
    plans, system_id = repo
    plans.add(system_id, _input(), created_by="mmuster")
    am = FakeAlertmanager()
    am.fail = True
    now = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)
    with pytest.raises(BundleError):
        schedule(plans, am, BERLIN, now=now)  # type: ignore[arg-type]
    am.fail = False
    assert schedule(plans, am, BERLIN, now=now) == 7  # type: ignore[arg-type]


def test_add_enforces_the_limit_itself(repo) -> None:
    """Die Obergrenze zählt in der Transaktion der Anlage,
    nicht nur vorab im Formular; zwei gleichzeitige Anlagen kommen nicht gemeinsam darüber."""
    plans, system_id = repo
    for _ in range(MAX_PLANS_PER_SERVER):
        plans.add(system_id, _input(), created_by="mmuster")
    with pytest.raises(PlanLimitError):
        plans.add(system_id, _input(), created_by="mmuster")
    assert plans.count(system_id) == MAX_PLANS_PER_SERVER


def test_deleting_the_server_deletes_its_plans(repo) -> None:
    plans, system_id = repo
    plans.add(system_id, _input(), created_by="mmuster")
    SystemRepository(plans._db).delete_system(system_id)
    assert plans.list() == []


# --- Seite ------------------------------------------------------------------------------------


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
        yield client, settings


def _user(client: TestClient, settings, name: str, role: str) -> str:
    database = Database(settings.database_path)
    database.migrate()
    Repository(database).create_user(name, OTHER, role, apps=["monitoring", "systems"])
    assert login(client, name, OTHER).status_code == 303
    return csrf_from(client.get("/account").text)


def test_page_adds_changes_skips_and_deletes_a_window(
    portal, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, settings = portal
    am = FakeAlertmanager()
    monkeypatch.setattr(AlertmanagerClient, "silences", lambda self: [])
    monkeypatch.setattr(AlertmanagerClient, "create_silence", FakeAlertmanager.create_silence)
    monkeypatch.setattr(AlertmanagerClient, "expire_silence", FakeAlertmanager.expire_silence)
    monkeypatch.setattr(AlertmanagerClient, "created", am.created, raising=False)
    monkeypatch.setattr(AlertmanagerClient, "expired", am.expired, raising=False)
    monkeypatch.setattr(AlertmanagerClient, "fail", False, raising=False)
    database = Database(settings.database_path)
    database.migrate()
    system_id = _system(database)
    token = _user(client, settings, "schreibt", ROLE_USER)

    page = client.get("/monitoring/silences?server=web01.example.test").text
    assert "Wartungsfenster anlegen" in page
    assert '<option value="web01.example.test" selected>' in page
    # Zwei Reiter, die Formulare klappen über ihrer Liste auf.
    plain = client.get("/monitoring/silences").text
    assert "data-tab-start" not in plain
    assert 'id="tab-stummschaltungen" href="#stummschaltungen"' in plain
    assert 'id="stummschaltungen" data-tab-panel' in plain
    assert 'id="wartungsfenster" data-tab-panel' in plain
    assert "tab-start.js" not in plain
    assert "tabs.js" in plain
    fold_plan = '<details class="create-fold" id="plan-form"'
    fold_once = '<details class="create-fold" id="wartung-einplanen"'
    assert f"{fold_plan} open>" in plain, "ohne Einträge offen"
    assert f"{fold_once} open>" in plain, "ohne Einträge offen"
    assert '<summary class="button primary">Wartung einplanen</summary>' in plain
    assert plain.index(fold_once) < plain.index('id="wartungsfenster" data-tab-panel')
    assert plain.index(fold_plan) > plain.index('id="wartungsfenster" data-tab-panel')

    form = {
        "csrf_token": token,
        "server": "web01.example.test",
        "rhythm": "weekly",
        "weekdays": ["1", "3"],
        "nth": "1",
        "weekday": "0",
        "offset_days": "0",
        "start_time": "22:00",
        "duration": "1:30",
        "valid_from": date.today().strftime("%d.%m.%Y"),
        "valid_until": "",
        "comment": "Windows-Updates",
    }
    bad = client.post("/monitoring/silences/plans", data={**form, "duration": "0:10"})
    assert bad.status_code == 400
    assert "Dauer in Schritten von 15 Minuten" in bad.text
    assert 'href="#plan-duration"' in bad.text, "der Sprunglink führt zum Feld"
    assert 'id="plan-duration"' in bad.text
    german = {
        **form,
        "start_time": "24:00",
        "valid_from": "01.02.2027",
        "valid_until": "31.02.2027",
    }
    bad = client.post("/monitoring/silences/plans", data={**german, "start_time": "24:00"})
    assert bad.status_code == 400
    assert "Uhrzeit als HH:MM" in bad.text
    assert 'name="valid_from" value="01.02.2027"' in bad.text
    assert 'name="valid_until" value="31.02.2027"' in bad.text
    past = client.post(
        "/monitoring/silences/maintenance",
        data={
            "csrf_token": token,
            "server": "web01.example.test",
            "start": "01.02.2026 22:00",
            "hours": "2",
            "comment": "x",
        },
    )
    assert past.status_code == 400
    assert "Der Beginn liegt in der Vergangenheit" in past.text
    assert 'name="start" value="01.02.2026 22:00"' in past.text
    # Der Fehler steht im Reiter „Wartungsfenster“, mit offenem Formular.
    assert '<nav class="page-tabs" data-tabs data-tab-start="wartungsfenster"' in bad.text
    assert f"{fold_plan} open>" in bad.text
    assert bad.text.index(fold_plan) < bad.text.index("Uhrzeit als HH:MM")
    wrong = client.post(
        "/monitoring/silences/maintenance",
        data={"csrf_token": token, "server": "", "start": "", "hours": "2", "comment": "x"},
    )
    assert wrong.status_code == 400
    assert "data-tab-start" not in wrong.text, "Fehler der einmaligen Wartung: erster Reiter"
    assert f"{fold_once} open>" in wrong.text
    answer = client.post("/monitoring/silences/plans", data=form, follow_redirects=False)
    assert answer.status_code == 303, answer.text
    assert answer.headers["location"] == ("/monitoring/silences?tab=wartungsfenster&msg=plan_added")
    after = client.get(answer.headers["location"]).text
    assert 'data-tab-start="wartungsfenster"' in after
    assert f"{fold_plan}>" in after, "mit einem Wartungsfenster ist das Formular zu"
    assert after.index(fold_plan) < after.index('<caption class="visually-hidden">Wartungsfenster')
    assert am.created, "Stummschaltungen der nächsten Woche"
    assert all(c[0] == {"server": "web01.example.test"} for c in am.created)

    plans = PlanRepository(database).list(system_id)
    assert [p.describe for p in plans] == ["Wöchentlich Di, Do, 22:00, 1 h 30 min"]
    plan_id = plans[0].id
    page = client.get("/monitoring/silences").text
    assert "Wöchentlich Di, Do, 22:00, 1 h 30 min" in page
    assert "Aussetzen" in page
    assert f'href="/systems/systems/{system_id}#wartungsfenster"' in page
    detail = client.get(f"/systems/systems/{system_id}").text
    assert 'id="wartungsfenster"' in detail
    assert "Wöchentlich Di, Do" in detail

    edit = client.get(f"/monitoring/silences?plan={plan_id}").text
    assert "Wartungsfenster bearbeiten" in edit
    assert f"{fold_plan} open>" in edit
    assert 'data-tab-start="wartungsfenster"' in edit
    assert 'value="1:30"' in edit
    count = len(am.created)
    answer = client.post(
        f"/monitoring/silences/plans/{plan_id}",
        data={**form, "rhythm": "daily", "duration": "2:00"},
        follow_redirects=False,
    )
    assert answer.status_code == 303
    assert len(am.created) > count
    assert PlanRepository(database).get(plan_id).describe == "Täglich, 22:00, 2 h"  # type: ignore[union-attr]

    upcoming = PlanRepository(database).get(plan_id).upcoming(BERLIN)  # type: ignore[union-attr]
    day = upcoming[-1][0]
    answer = client.post(
        f"/monitoring/silences/plans/{plan_id}/skip",
        data={"csrf_token": token, "day": day.isoformat(), "skip": "1"},
        follow_redirects=False,
    )
    assert answer.headers["location"] == (
        "/monitoring/silences?tab=wartungsfenster&msg=plan_skipped"
    )
    assert day in PlanRepository(database).get(plan_id).skips  # type: ignore[union-attr]

    answer = client.post(
        f"/monitoring/silences/plans/{plan_id}/delete",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert answer.headers["location"] == (
        "/monitoring/silences?tab=wartungsfenster&msg=plan_deleted"
    )
    assert PlanRepository(database).list() == []
    with database.connect() as conn:
        actions = [r["action"] for r in conn.execute("SELECT action FROM audit_log")]
    for action in (
        "Wartungsfenster anlegen",
        "Wartungsfenster ändern",
        "Wartungstermin aussetzen",
        "Wartungsfenster löschen",
    ):
        assert action in actions, action


def test_readers_see_windows_but_cannot_change_them(portal) -> None:
    client, settings = portal
    token = _user(client, settings, "liest", ROLE_VIEWER)
    page = client.get("/monitoring/silences").text
    assert "Wartungsfenster anlegen" not in page
    for path in (
        "/monitoring/silences/plans",
        "/monitoring/silences/plans/1",
        "/monitoring/silences/plans/1/delete",
        "/monitoring/silences/plans/1/skip",
    ):
        assert client.post(path, data={"csrf_token": token}).status_code == 403, path
