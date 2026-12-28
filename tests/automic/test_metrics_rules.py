"""Seit 3.40.0: Messwerte und Alarmregeln der Anwendung „Automic“."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from pathlib import Path

from infraportal.automic.client import parse_run
from infraportal.automic.evaluate import Absent, Evaluation, Overdue
from infraportal.automic.metrics import automic_families
from infraportal.automic.repository import Run
from infraportal.config import load_settings
from infraportal.db import Database
from infraportal.integrations.prometheus.exposition import render
from infraportal.monitoring.config import MonitoringSettings
from infraportal.monitoring.receivers import ReceiverStore
from infraportal.monitoring.rules import RuleInputs, rule_file
from infraportal.monitoring.service import MonitoringService
from infraportal.teams import parse_rules

from ..conftest import base_env
from .fake import NOW, SETTINGS, TOKEN, URL, row


def run(*args: object, **kwargs: object) -> Run:
    return Run(**parse_run(row(*args, **kwargs)).__dict__)  # type: ignore[arg-type]


def test_unconfigured_only_says_so() -> None:
    text = render(automic_families(Evaluation(now=NOW), replace(SETTINGS, token="")))
    assert "portal_automic_configured 0" in text
    assert "portal_automic_fetch_ok" not in text


def test_names_appear_only_for_affected_runs_and_jobs() -> None:
    failed = run(1, "JOBS.FEHLER", status=1800, status_text="ENDED_NOT_OK")
    hanging = run(2, "JOBS.HAENGT", end=None, status=1550)
    evaluation = Evaluation(
        now=NOW,
        failed=[failed],
        overdue=[Overdue(hanging, timedelta(hours=5), timedelta(hours=4), False)],
        absent=[
            Absent(
                "JOBS.AUS",
                "JOBS",
                NOW - timedelta(hours=3),
                timedelta(hours=1),
                timedelta(hours=2, minutes=15),
                timedelta(hours=3),
            )
        ],
        watched=7,
        last_activation=NOW - timedelta(minutes=2),
        last_success=NOW,
        fetched=True,
    )
    evaluation.counts[("JOBS", "ok")] = 40
    text = render(automic_families(evaluation, SETTINGS))
    assert "portal_automic_fetch_ok 1" in text
    assert 'portal_automic_fetch_failures{reason="erreichbarkeit"} 0' in text
    assert (
        'portal_automic_run_failed{name="JOBS.FEHLER",run_id="1",status="1800",'
        'status_text="ENDED_NOT_OK",type="JOBS"} 1'
    ) in text
    assert 'portal_automic_run_overdue_seconds{limit_seconds="14400",name="JOBS.HAENGT"' in text
    assert (
        'portal_automic_job_absent_seconds{name="JOBS.AUS",type="JOBS",usual_seconds="3600"}'
        in text
    )
    assert 'portal_automic_runs_last_day{state="ok",type="JOBS"} 40' in text
    assert "portal_automic_jobs_watched 7" in text
    assert f"portal_automic_last_activation_timestamp_seconds {int(NOW.timestamp()) - 120}" in text


def test_failures_in_a_row_name_the_reason() -> None:
    evaluation = Evaluation(now=NOW, failures_in_a_row=3, auth_failed=True, fetched=True)
    text = render(automic_families(evaluation, SETTINGS))
    assert 'portal_automic_fetch_failures{reason="anmeldung"} 3' in text
    assert "portal_automic_fetch_ok 0" in text


def _inputs(**changes: object) -> RuleInputs:
    base = RuleInputs(
        settings=MonitoringSettings(),
        base_url="https://portal.example.test",
        forecast_warn_days=30,
        systems=False,
        certificates=False,
        endpoints=False,
    )
    return replace(base, **changes)


def _automic_group(inputs: RuleInputs) -> list[dict]:
    groups = {group["name"]: group["rules"] for group in rule_file(inputs)["groups"]}
    return groups.get("portal-automic", [])


def test_rules_have_the_decided_names_and_severities() -> None:
    rules = _automic_group(_inputs(automic=True, automic_silence_minutes=30))
    found = {rule["alert"]: rule["labels"]["severity"] for rule in rules}
    assert found == {
        "AutomicJobFehler": "critical",
        "AutomicJobLaeuftZuLange": "warning",
        "AutomicStille": "critical",
        "AutomicJobBleibtAus": "warning",
        "AutomicNichtErreichbar": "critical",
        # Seit 3.67.0: eigene Laufzeitstatistik je Objekt.
        "AutomicJobLaeuftLaengerAlsSonst": "warning",
        "AutomicJobKuerzerAlsSonst": "warning",
    }
    silence = next(rule for rule in rules if rule["alert"] == "AutomicStille")
    assert "> 1800" in silence["expr"]
    assert "portal_automic_fetch_ok == 1" in silence["expr"]
    unreachable = next(rule for rule in rules if rule["alert"] == "AutomicNichtErreichbar")
    assert unreachable["expr"] == "portal_automic_fetch_failures >= 3"
    assert all(
        rule["annotations"]["url"] == "https://portal.example.test/automic/" for rule in rules
    )


def test_no_silence_rule_at_zero_and_no_group_without_automic() -> None:
    names = [rule["alert"] for rule in _automic_group(_inputs(automic=True))]
    assert "AutomicStille" not in names
    assert len(names) == 6
    assert _automic_group(_inputs()) == []


def test_the_service_switches_the_rules_with_the_setup(tmp_path: Path) -> None:
    plain = load_settings(base_env(tmp_path))
    database = Database(plain.database_path)
    database.migrate()

    def service(settings) -> MonitoringService:
        receivers = ReceiverStore(database, lambda: None)  # type: ignore[arg-type,return-value]
        return MonitoringService(database, settings, receivers, systems=False, certificates=False)

    off = service(plain).rule_inputs()
    assert not off.automic
    settings = load_settings(
        {
            **base_env(tmp_path),
            "AUTOMIC_URL": URL,
            "AUTOMIC_CLIENT": "100",
            "AUTOMIC_TOKEN": TOKEN,
            "AUTOMIC_SILENCE_MINUTES": "45",
        }
    )
    on = service(settings).rule_inputs()
    assert on.automic
    assert on.automic_silence_minutes == 45


def test_team_label_from_rules() -> None:
    """Seit 3.45.0: Sachgebiet nach Objektname, nur wenn eine Regel passt."""
    settings = replace(SETTINGS, team_rules=parse_rules(["JOBS.FI.* = Finanzen"]))
    evaluation = Evaluation(
        now=NOW,
        failed=[run(1, "JOBS.FI.LAUF", status=1800), run(2, "JOBS.ANDERS", status=1800)],
        fetched=True,
    )
    lines = [
        line
        for line in render(automic_families(evaluation, settings)).splitlines()
        if line.startswith("portal_automic_run_failed{")
    ]
    assert any('name="JOBS.FI.LAUF"' in line and 'sachgebiet="Finanzen"' in line for line in lines)
    assert any('name="JOBS.ANDERS"' in line and "sachgebiet" not in line for line in lines)
