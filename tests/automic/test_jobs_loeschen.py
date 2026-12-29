"""Ein in Automic abgeschalteter Job wird im Portal gelöscht: Läufe und Alarme verschwinden, der
nächste Abruf bringt sie nicht zurück, ein späterer Lauf schon."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from dataclasses import dataclass, field
from datetime import timedelta

import pytest

from infraportal import teamscope
from infraportal.alertgone import AUTOMIC_JOB_ALERTS, REPORTED_CHECK_ALERTS, without_gone
from infraportal.automic.client import parse_run
from infraportal.automic.evaluate import evaluate
from infraportal.automic.jobs import MAX_JOBS, JobStore, findings
from infraportal.automic.metrics import automic_families
from infraportal.automic.reported import ReportedCheck, matching
from infraportal.automic.repository import AutomicRepository
from infraportal.db import Database, utc_now
from infraportal.monitoring import rules
from infraportal.monitoring.pushchecks import PushCheckRepository
from infraportal.monitoring.pushchecks import ReportedCheck as Reported
from infraportal.repository import ROLE_USER, ROLE_VIEWER, Repository
from infraportal.teams import TeamRule

from ..conftest import csrf_from, login
from .fake import row
from .test_web import OTHER, as_user, configured, fill  # noqa: F401 - configured ist ein Fixture

DELETE = "/automic/jobs/loeschen"
TYPES = ("JOBS", "JOBP", "JSCH")


@dataclass(frozen=True)
class FakeAlert:
    name: str
    labels: dict[str, str] = field(default_factory=dict)


def database_of(settings) -> Database:
    return Database(settings.database_path)


def state(settings):
    return evaluate(AutomicRepository(database_of(settings)), settings.automic, utc_now())


def names(settings) -> set[str]:
    return {job.name for job in JobStore(database_of(settings)).all(TYPES)}


def audit(settings) -> list[tuple[str, str]]:
    with closing(sqlite3.connect(settings.database_path)) as conn:
        return conn.execute(
            "SELECT action, target FROM audit_log WHERE action IN"
            " ('Automic-Job löschen', 'Gemeldete Prüfung löschen') ORDER BY id"
        ).fetchall()


def confirmed(client, token: str, *jobs: str, **extra: object):
    data = {"csrf_token": token, "confirm": "1", "name": list(jobs), **extra}
    return client.post(DELETE, data=data, follow_redirects=False)


def test_deleting_asks_first_and_then_removes_runs_and_alarms(configured) -> None:  # noqa: F811
    client, settings = configured
    fill(settings)
    assert login(client).status_code == 303
    page = client.get("/automic/jobs").text
    assert page.index("JOBS.FEHLER") < page.index("JOBS.GUT")
    assert "REPORT.VERSTECKT" not in page
    token = csrf_from(page)
    ask = client.post(DELETE, data={"csrf_token": token, "name": ["JOBS.FEHLER", "JOBS.HAENGT"]})
    assert "2 Jobs löschen?" in ask.text
    assert "In Automic ändert sich nichts." in ask.text
    assert names(settings) == {"JOBS.FEHLER", "JOBS.HAENGT", "JOBS.GUT"}

    answer = confirmed(client, token, "JOBS.FEHLER", "JOBS.HAENGT", reason=" abgeschaltet ")
    assert answer.headers["location"].endswith("/automic/jobs?msg=jobs_deleted")
    assert names(settings) == {"JOBS.GUT"}
    result = state(settings)
    assert findings(result) == {}
    for family in automic_families(result, settings.automic):
        if family.name.startswith(("portal_automic_run_", "portal_automic_job_")):
            assert family.samples == [], family.name
    assert audit(settings) == [
        ("Automic-Job löschen", "JOBS.FEHLER (1 Lauf), Grund: abgeschaltet"),
        ("Automic-Job löschen", "JOBS.HAENGT (1 Lauf), Grund: abgeschaltet"),
    ]


def test_the_next_fetch_does_not_bring_it_back_but_a_later_run_does(tmp_path) -> None:
    database = Database(tmp_path / "portal.sqlite3")
    database.migrate()
    repository, store, now = AutomicRepository(database), JobStore(database), utc_now()
    before = now - timedelta(minutes=5)
    old = parse_run(row(1, "JOBS.ALT", status=1800, activation=before))
    repository.store([old], now=now)
    repository.mark_cleared("JOBS.ALT", before, by="kim", now=now)
    assert store.delete("JOBS.ALT", now=now) == 1
    assert repository.cleared() == {}
    assert store.delete("JOBS.ALT", now=now) == 0
    # Der Abruf liest denselben Lauf und einen kurz vor dem Löschen aktivierten.
    late = parse_run(row(2, "JOBS.ALT", activation=now - timedelta(minutes=1)))
    assert repository.store([old, late], now=now) == 0
    assert store.all(TYPES) == []
    # Für die Stille im Mandanten zählen sie weiter.
    assert repository.last_activation() == late.activation_time

    again = parse_run(row(3, "JOBS.ALT", status=1800, activation=now + timedelta(minutes=1)))
    assert repository.store([old, late, again], now=now) == 1
    assert [(job.name, job.runs) for job in store.all(TYPES)] == [("JOBS.ALT", 1)]


def test_the_mark_goes_with_the_retention_of_the_runs(tmp_path) -> None:
    database = Database(tmp_path / "portal.sqlite3")
    database.migrate()
    repository, now = AutomicRepository(database), utc_now()
    repository.store([parse_run(row(1, "JOBS.ALT", activation=now))], now=now)
    JobStore(database).delete("JOBS.ALT", now=now)
    repository.purge(now - timedelta(days=1))
    assert repository.last_activation() is not None
    repository.purge(now + timedelta(minutes=1))
    assert repository.last_activation() is None


def test_reading_users_cannot_delete(configured) -> None:  # noqa: F811
    client, settings = configured
    fill(settings)
    token = as_user(client, settings, "leser", ROLE_VIEWER)
    page = client.get("/automic/jobs").text
    assert "Ausgewählte löschen" not in page
    assert "Job löschen" not in client.get("/automic/").text
    assert client.get(f"{DELETE}?name=JOBS.GUT").status_code == 403
    assert confirmed(client, token, "JOBS.GUT").status_code == 403
    assert "JOBS.GUT" in names(settings)


def test_wrong_input_changes_nothing(configured) -> None:  # noqa: F811
    client, settings = configured
    fill(settings)
    token = as_user(client, settings, "kim", ROLE_USER)
    assert confirmed(client, "falsch", "JOBS.GUT").status_code == 403
    for jobs, msg in (
        ((), "job_none"),
        (("JOBS.UNBEKANNT",), "job_gone"),
        (("REPORT.VERSTECKT",), "job_gone"),
        (tuple(f"JOBS.{n}" for n in range(MAX_JOBS + 1)), "job_many"),
    ):
        assert confirmed(client, token, *jobs).headers["location"].endswith(msg), msg
    assert len(names(settings)) == 3
    assert audit(settings) == []


def test_only_own_teams(tmp_path) -> None:
    database = Database(tmp_path / "portal.sqlite3")
    database.migrate()
    now, store = utc_now(), JobStore(database)
    AutomicRepository(database).store(
        [
            parse_run(row(1, "JOBS.FI.A", activation=now)),
            parse_run(row(2, "JOBS.HR.B", activation=now)),
        ],
        now=now,
    )
    teamscope.configure(automic_rules=(TeamRule("JOBS.FI.*", "Finanzen"),))
    try:
        with teamscope.restricted(["Finanzen"]):
            assert [job.name for job in store.find(["JOBS.FI.A", "JOBS.HR.B"], TYPES)] == [
                "JOBS.FI.A"
            ]
            assert store.delete("JOBS.FI.A", now=now) == 1
    finally:
        teamscope.configure()
    assert [job.name for job in store.all(TYPES)] == ["JOBS.HR.B"]


@pytest.mark.parametrize(
    ("job", "check", "fits"),
    [
        ("JOBS.LIZENZEN_MELDEN", "Lizenzen melden", True),
        ("JOBS.LIZENZEN", "Lizenzen: Lauf Mandant 1", True),
        ("JOBS.FI.MONAT.LAUF", "JOBS.FI.MONAT.LAUF", True),
        ("JOBS.AB", "Abgleich Konten", False),
        ("JOBS.AB", "ab", True),
        ("JOBS.LIZENZEN", "Zertifikate", False),
    ],
)
def test_checks_with_a_similar_name(job: str, check: str, fits: bool) -> None:
    assert bool(matching([job], [ReportedCheck(1, check, "in Ordnung")])) is fits


def test_reported_checks_are_offered_and_deleted_only_when_ticked(configured) -> None:  # noqa: F811
    client, settings = configured
    fill(settings)
    checks = PushCheckRepository(database_of(settings))
    checks.store("app01.example.test", [Reported("Fehler", "ok"), Reported("Anderes", "ok")])
    ids = {check.name: check.id for check in checks.all()}
    # Ohne Rolle im Monitoring gibt es kein Angebot, und eine untergeschobene Nummer zählt nicht.
    token = as_user(client, settings, "kim", ROLE_USER)
    assert "mitlöschen" not in client.get(f"{DELETE}?name=JOBS.FEHLER").text
    confirmed(client, token, "JOBS.GUT", check=str(ids["Fehler"]))
    assert len(checks.all()) == 2
    client.cookies.clear()
    assert login(client).status_code == 303
    page = client.get(f"{DELETE}?name=JOBS.FEHLER").text
    assert "Gemeldete Prüfungen mitlöschen" in page
    assert "Anderes" not in page
    answer = confirmed(
        client, csrf_from(page), "JOBS.FEHLER", check=[str(number) for number in ids.values()]
    )
    assert answer.headers["location"].endswith("msg=job_deleted")
    assert [check.name for check in checks.all()] == ["Anderes"]
    assert audit(settings)[-1] == ("Gemeldete Prüfung löschen", "Fehler")


def test_alarms_of_deleted_things_disappear_from_the_lists(configured) -> None:  # noqa: F811
    _, settings = configured
    fill(settings)
    database = database_of(settings)
    checks = PushCheckRepository(database)
    checks.store("app01.example.test", [Reported("Bleibt", "critical")])
    known = str(checks.all()[0].id)
    alerts = [
        FakeAlert("AutomicJobFehler", {"name": "JOBS.FEHLER"}),
        FakeAlert("AutomicJobBleibtAus", {"name": "JOBS.GUT"}),
        FakeAlert("AutomicJobBleibtAus", {"name": "JOBS.NIE.GESEHEN"}),
        FakeAlert("PruefungVeraltet", {"id": known}),
        FakeAlert("PruefungMeldetFehler", {"id": "99999"}),
        FakeAlert("ServerNichtErreichbar", {"name": "JOBS.FEHLER"}),
    ]
    assert without_gone(database, alerts) == [*alerts[:4], alerts[5]]
    now = utc_now()
    JobStore(database).delete("JOBS.FEHLER", now=now)
    assert without_gone(database, alerts) == [*alerts[1:4], alerts[5]]
    # Läuft der Job wieder und scheitert, steht der Alarm wieder da.
    later = parse_run(row(8, "JOBS.FEHLER", status=1800, activation=now + timedelta(minutes=1)))
    AutomicRepository(database).store([later], now=now)
    assert alerts[0] in without_gone(database, alerts)


def test_the_alarm_names_are_those_of_the_rules() -> None:
    assert {
        rules.AUTOMIC_FAILED,
        rules.AUTOMIC_OVERDUE,
        rules.AUTOMIC_LONGER,
        rules.AUTOMIC_SHORTER,
        rules.AUTOMIC_ABSENT,
    } == AUTOMIC_JOB_ALERTS
    assert {rules.PUSH_CHECK_FAILS, rules.PUSH_CHECK_STALE} == REPORTED_CHECK_ALERTS


def test_links_on_overview_and_run_page(configured) -> None:  # noqa: F811
    client, settings = configured
    fill(settings)
    assert login(client).status_code == 303
    for page in ("/automic/", "/automic/runs/1"):
        assert f"{DELETE}?name=JOBS.FEHLER" in client.get(page).text, page
    assert "Job löschen?" in client.get(f"{DELETE}?name=JOBS.FEHLER").text


def test_the_admin_of_another_app_needs_the_role_here(configured) -> None:  # noqa: F811
    client, settings = configured
    fill(settings)
    Repository(database_of(settings)).create_user("fremd", OTHER, ROLE_USER, apps=["systems"])
    assert login(client, "fremd", OTHER).status_code == 303
    assert client.get("/automic/jobs", follow_redirects=False).status_code in (303, 403)
