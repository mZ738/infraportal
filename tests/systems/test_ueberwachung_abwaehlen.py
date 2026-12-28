"""Seit 3.51.0: Überwachung je Dienst und je geplanter Aufgabe abwählbar; klappbare Abschnitte.

Vorgabe ist „an“ für alles, wie zuvor. Was an einem Server abgewählt ist, fehlt im Ergebnis der
Prüfungen und damit in Kennzeichen, Kennzahlen und Alarmen. Der Eintrag gilt nur für den einen
Dienst oder die eine Aufgabe an dem einen Server.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import Settings
from infraportal.db import Database, utc_now
from infraportal.repository import ROLE_VIEWER, Repository
from infraportal.systems.checks import Findings
from infraportal.web import create_app

from ..conftest import base_env, csrf_from, load_settings_api, login
from .conftest import AUTH, OTHER, READ_TOKEN, REPORT, TOKEN, report
from .test_pruefungen import service, task

PAGE = "/systems/systems/1"
WATCH = "/systems/systems/1/watch"
FAILED = 1


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return load_settings_api(
        {**base_env(tmp_path), "API_TOKEN": TOKEN, "API_READ_TOKEN": READ_TOKEN}
    )


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    app = create_app(settings, start_scheduler=False)
    with TestClient(app, base_url="https://portal.example.test") as client:
        data = report(
            services=[
                service("appdienst"),
                service("zweiter"),
                service("vonhand", start_type="Manual"),
            ],
            tasks=[task("\\Sicherung", FAILED), task("\\Bericht", FAILED)],
        )
        assert client.post(REPORT, json=data, headers=AUTH).status_code == 200
        login(client)
        yield client


def findings(client: TestClient) -> Findings:
    systems = client.app.state.systems.state  # type: ignore[attr-defined]
    return systems.checks.assess_one(systems.repository.get_system(1), utc_now())


def switch(client: TestClient, kind: str, name: str, watch: str, **more: str):
    token = csrf_from(client.get("/account").text)
    data = {"csrf_token": token, "kind": kind, "name": name, "watch": watch, **more}
    return client.post(WATCH, data=data, follow_redirects=False)


def rows(settings: Settings) -> list[tuple[str, str, str]]:
    with closing(sqlite3.connect(settings.database_path)) as conn:
        return conn.execute(
            "SELECT kind, name, set_by FROM check_unwatched ORDER BY kind, name"
        ).fetchall()


def audit(settings: Settings) -> list[str]:
    with closing(sqlite3.connect(settings.database_path)) as conn:
        return [
            row[0]
            for row in conn.execute(
                "SELECT target FROM audit_log WHERE action = 'Überwachung ändern' ORDER BY id"
            )
        ]


def test_everything_is_watched_by_default(client: TestClient, settings: Settings) -> None:
    found = findings(client)
    assert [s.name for s in found.stopped_services] == ["appdienst", "zweiter"]
    assert [t.path for t in found.failed_tasks] == ["\\Bericht", "\\Sicherung"]
    assert rows(settings) == []
    page = client.get(PAGE).text
    assert page.count("<th>Überwachung</th>") == 2
    assert page.count(">ausschalten</button>") == 4
    assert "einschalten</button>" not in page
    # Ein Dienst mit Start „manuell“ wird nie geprüft und hat keinen Schalter.
    assert 'name="name" value="vonhand"' not in page


def test_an_unwatched_service_is_not_reported(client: TestClient, settings: Settings) -> None:
    response = switch(client, "service", "appdienst", "0")
    assert response.headers["location"] == f"{PAGE}?msg=watch_off#services"
    assert rows(settings) == [("service", "appdienst", "admin")]
    assert [s.name for s in findings(client).stopped_services] == ["zweiter"]
    assert audit(settings) == ["web01.firma.example: Dienst appdienst: aus"]
    page = client.get(response.headers["location"]).text
    assert "Die Überwachung ist ausgeschaltet." in page
    assert page.count(">einschalten</button>") == 1
    # Ein zweites Mal ändert nichts und schreibt nichts ins Protokoll.
    switch(client, "service", "appdienst", "0")
    assert len(audit(settings)) == 1

    response = switch(client, "service", "appdienst", "1", all="1")
    assert response.headers["location"] == f"{PAGE}?msg=watch_on&dienste=alle#services"
    assert rows(settings) == []
    assert [s.name for s in findings(client).stopped_services] == ["appdienst", "zweiter"]


def test_an_unwatched_task_is_not_reported(client: TestClient, settings: Settings) -> None:
    response = switch(client, "task", "\\Sicherung", "0")
    assert response.headers["location"] == f"{PAGE}?msg=watch_off#aufgaben"
    assert rows(settings) == [("task", "\\Sicherung", "admin")]
    found = findings(client)
    assert [t.path for t in found.failed_tasks] == ["\\Bericht"]
    # Dienste bleiben davon unberührt.
    assert len(found.stopped_services) == 2
    page = client.get(PAGE).text
    assert "<strong>aus</strong>" in page
    # Die Übersicht der Server folgt demselben Ergebnis.
    switch(client, "task", "\\Bericht", "0")
    assert findings(client).failed_tasks == ()


def test_the_setting_survives_the_next_report(client: TestClient) -> None:
    switch(client, "service", "appdienst", "0")
    again = report(services=[service("appdienst"), service("zweiter")])
    assert client.post(REPORT, json=again, headers=AUTH).status_code == 200
    assert [s.name for s in findings(client).stopped_services] == ["zweiter"]


@pytest.mark.parametrize(
    ("kind", "name"),
    [
        ("service", "gibtesnicht"),
        ("service", "vonhand"),
        ("task", "\\Fehlt"),
        ("anderes", "appdienst"),
        ("service", ""),
    ],
)
def test_only_reported_and_checked_entries_can_be_switched_off(
    client: TestClient, settings: Settings, kind: str, name: str
) -> None:
    assert switch(client, kind, name, "0").status_code == 404
    assert rows(settings) == []


def test_read_only_users_see_the_state_but_no_switch(
    client: TestClient, settings: Settings
) -> None:
    switch(client, "service", "appdienst", "0")
    Repository(Database(settings.database_path)).create_user(
        "mit", OTHER, ROLE_VIEWER, apps=["systems"]
    )
    client.cookies.clear()
    login(client, "mit", OTHER)
    page = client.get(PAGE).text
    assert "<strong>aus</strong>" in page
    assert "/watch" not in page
    assert switch(client, "service", "appdienst", "1").status_code == 403
    assert rows(settings) == [("service", "appdienst", "admin")]


def test_the_sections_fold(client: TestClient) -> None:
    page = client.get(PAGE).text
    for name in ("gemeldet", "aufgaben", "erreichbarkeit", "certificates", "aufgaben-verweise"):
        marker = f'<details class="fold" data-fold="{name}">'
        present = marker in page
        # Erreichbarkeit, Zertifikate und Verweise gibt es nur, wenn die Seite sie zeigt.
        title = {
            "gemeldet": "Gemeldete Daten",
            "aufgaben": "Geplante Aufgaben",
            "erreichbarkeit": "Erreichbarkeit <span",
            "certificates": "Zertifikate auf dem Server",
            "aufgaben-verweise": "Aufgaben, die hierauf verweisen",
        }[name]
        assert present == (title in page), name
    assert 'data-fold="gemeldet"' in page
    assert 'data-fold="aufgaben"' in page
    # Eingeklappt als Vorgabe: Kein klappbarer Abschnitt der Seite ist von sich aus offen.
    assert '<details class="fold' in page
    assert "data-fold=" in page
    assert '" open>' not in page
    assert page.count("<details") == page.count("</details>")
