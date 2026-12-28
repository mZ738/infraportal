"""Seit 3.63.0: Fehlläufe eines Automic-Objekts als geklärt markieren.

Geklärt gilt bis zum jüngsten Fehllauf des Objekts: Die Meldung endet, ein später aktivierter
Lauf, der scheitert, meldet sich wieder. Ein blockierter Lauf lässt sich nicht klären.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing

from infraportal.automic.client import parse_run
from infraportal.automic.evaluate import evaluate
from infraportal.automic.metrics import automic_families
from infraportal.automic.repository import AutomicRepository
from infraportal.db import Database, utc_now
from infraportal.monitoring import rules
from infraportal.repository import ROLE_USER, ROLE_VIEWER

from ..conftest import csrf_from, login, name_person
from .fake import row
from .test_web import as_user, configured, fill  # noqa: F401 - configured ist ein Fixture

CLEAR = "/automic/geklaert"


def repository_of(settings) -> AutomicRepository:
    return AutomicRepository(Database(settings.database_path))


def state(settings):
    return evaluate(repository_of(settings), settings.automic, utc_now())


def audit(settings) -> list[tuple[str, str]]:
    with closing(sqlite3.connect(settings.database_path)) as conn:
        return conn.execute(
            "SELECT action, target FROM audit_log WHERE action LIKE 'Automic-Fehllauf%' ORDER BY id"
        ).fetchall()


def test_a_failed_run_is_cleared_and_a_later_failure_counts_again(configured) -> None:  # noqa: F811
    client, settings = configured
    fill(settings)
    assert login(client).status_code == 303
    assert [run.name for run in state(settings).failed] == ["JOBS.FEHLER"]
    page = client.get("/automic/").text
    assert "Als geklärt markieren" in page
    token = csrf_from(page)
    answer = client.post(
        CLEAR,
        data={"csrf_token": token, "name": "JOBS.FEHLER", "reason": "  Platte  voll, bereinigt "},
        follow_redirects=False,
    )
    assert answer.status_code == 303
    assert "msg=cleared" in answer.headers["location"]
    found = state(settings)
    assert found.failed == []
    assert [run.name for run in found.cleared] == ["JOBS.FEHLER"]
    assert found.marks["JOBS.FEHLER"].reason == "Platte voll, bereinigt"
    page = client.get("/automic/").text
    assert "Geklärt" in page
    assert "Platte voll, bereinigt" in page
    assert "Wieder öffnen" in page
    shown = name_person(settings.database_path, "admin", "Muster, Kim")
    assert f"von {shown} am " in client.get("/automic/").text
    assert audit(settings)[0][0] == "Automic-Fehllauf als geklärt markieren"
    assert audit(settings)[0][1].startswith("JOBS.FEHLER, bis ")
    # Kein Wert mehr für den Alarm.
    families = {f.name: f for f in automic_families(found, settings.automic)}
    assert families["portal_automic_run_failed"].samples == []
    assert families["portal_automic_run_failed_timestamp_seconds"].samples == []
    # Ein später aktivierter Lauf, der scheitert, meldet sich wieder.
    now = utc_now()
    repository_of(settings).store(
        [parse_run(row(7, "JOBS.FEHLER", status=1800, status_text="ENDED_NOT_OK", activation=now))],
        now=now,
    )
    found = state(settings)
    assert [run.run_id for run in found.failed] == [7]
    assert [run.run_id for run in found.cleared] == [1]


def test_reopen_brings_the_failure_back(configured) -> None:  # noqa: F811
    client, settings = configured
    fill(settings)
    assert login(client).status_code == 303
    token = csrf_from(client.get("/automic/").text)
    client.post(CLEAR, data={"csrf_token": token, "name": "JOBS.FEHLER"})
    answer = client.post(
        CLEAR,
        data={"csrf_token": token, "name": "JOBS.FEHLER", "reopen": "1"},
        follow_redirects=False,
    )
    assert "msg=reopened" in answer.headers["location"]
    assert [run.name for run in state(settings).failed] == ["JOBS.FEHLER"]
    assert [action for action, _ in audit(settings)] == [
        "Automic-Fehllauf als geklärt markieren",
        "Automic-Fehllauf wieder öffnen",
    ]


def test_blocked_runs_and_unknown_objects_cannot_be_cleared(configured) -> None:  # noqa: F811
    client, settings = configured
    fill(settings)
    now = utc_now()
    repository_of(settings).store(
        [
            parse_run(
                row(
                    8,
                    "JOBS.BLOCKIERT",
                    status=1560,
                    end=None,
                    status_text="Blocked",
                    activation=now,
                )
            )
        ],
        now=now,
    )
    assert login(client).status_code == 303
    page = client.get("/automic/").text
    assert "blockiert: endet in Automic" in page
    token = csrf_from(page)
    for name in ("JOBS.BLOCKIERT", "JOBS.GIBT.ES.NICHT", "JOBS.GUT"):
        answer = client.post(
            CLEAR, data={"csrf_token": token, "name": name}, follow_redirects=False
        )
        assert "msg=nothing" in answer.headers["location"], name
    assert repository_of(settings).cleared() == {}
    assert audit(settings) == []


def test_read_only_may_not_clear(configured) -> None:  # noqa: F811
    client, settings = configured
    fill(settings)
    token = as_user(client, settings, "liest", ROLE_VIEWER)
    assert 'action="/automic/geklaert"' not in client.get("/automic/").text
    assert client.post(CLEAR, data={"csrf_token": token, "name": "JOBS.FEHLER"}).status_code == 403
    client.post("/logout", data={"csrf_token": token})
    token = as_user(client, settings, "schreibt", ROLE_USER)
    answer = client.post(
        CLEAR, data={"csrf_token": token, "name": "JOBS.FEHLER"}, follow_redirects=False
    )
    assert "msg=cleared" in answer.headers["location"]


def test_metric_and_rule_carry_the_moment_of_the_failure(configured) -> None:  # noqa: F811
    _, settings = configured
    fill(settings)
    found = state(settings)
    families = {f.name: f for f in automic_families(found, settings.automic)}
    (sample,) = families["portal_automic_run_failed_timestamp_seconds"].samples
    run = found.failed[0]
    assert sample == (
        {"run_id": str(run.run_id)},
        int((run.end_time or run.activation_time).timestamp()),
    )
    template = rules._occurred_from("portal_automic_run_failed_timestamp_seconds", "run_id")
    assert template == (
        '{{ with printf "portal_automic_run_failed_timestamp_seconds{run_id=%q}"'
        " $labels.run_id | query }}{{ . | first | value }}{{ end }}"
    )
