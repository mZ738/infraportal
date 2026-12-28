"""Seit 3.40.0: Seiten der Anwendung „Automic“ - Liste, Rechte, Start, Abruf, AWI."""

from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.automic.client import parse_run
from infraportal.automic.repository import AutomicRepository
from infraportal.db import Database, utc_now
from infraportal.env import ConfigError
from infraportal.repository import ROLE_USER, ROLE_VIEWER, Repository

from ..conftest import base_env, csrf_from, load_settings_api, login, make_client
from .fake import TOKEN, URL, FakeAutomic, row

OTHER = "Ein-anderes-Passwort-2026!"
PAGES = ("/automic/", "/automic/runs", "/automic/start", "/automic/fetches")


def env(tmp_path: Path, **extra: str) -> dict[str, str]:
    return {
        **base_env(tmp_path),
        "AUTOMIC_URL": URL,
        "AUTOMIC_CLIENT": "100",
        "AUTOMIC_TOKEN": TOKEN,
        "AUTOMIC_STARTABLE": "JOBS.BEISPIEL.TAEGLICH\nJOBP.BEISPIEL.MONAT",
        **extra,
    }


@pytest.fixture
def configured(tmp_path: Path):
    settings = load_settings_api(env(tmp_path, AUTOMIC_AWI_URL="https://awi.example.test"))
    with make_client(settings) as client:
        yield client, settings


def fake_of(client: TestClient) -> FakeAutomic:
    fake = FakeAutomic(started_run_id=9001)
    client.app.state.automic.state.sync.client.transport = fake
    return fake


def fill(settings) -> None:
    database = Database(settings.database_path)
    database.migrate()
    now = utc_now()
    repository = AutomicRepository(database)
    repository.store(
        [
            parse_run(
                row(
                    1,
                    "JOBS.FEHLER",
                    status=1800,
                    status_text="ENDED_NOT_OK",
                    activation=now - timedelta(minutes=30),
                )
            ),
            parse_run(
                row(
                    2,
                    "JOBS.HAENGT",
                    status=1550,
                    end=None,
                    status_text="Active",
                    activation=now - timedelta(hours=5),
                )
            ),
            parse_run(
                row(3, "REPORT.VERSTECKT", type="REPORT", activation=now - timedelta(minutes=20))
            ),
            parse_run(row(4, "JOBS.GUT", activation=now - timedelta(minutes=10))),
        ],
        now=now,
    )
    repository.record_fetch(now, ok=True, kind="initial", rows=4, message="4 Läufe gelesen")


def as_user(client: TestClient, settings, name: str, role: str) -> str:
    database = Database(settings.database_path)
    database.migrate()
    Repository(database).create_user(name, OTHER, role, apps=["automic"])
    assert login(client, name, OTHER).status_code == 303
    return csrf_from(client.get("/account").text)


def audit(settings) -> list[tuple[str, str, str]]:
    with closing(sqlite3.connect(settings.database_path)) as conn:
        return conn.execute(
            "SELECT action, target, outcome FROM audit_log WHERE action IN"
            " ('Automic-Objekt starten', 'Verbindung zu Automic prüfen',"
            " 'Läufe aus Automic abrufen', 'Beschreibung eines Automic-Objekts setzen')"
            " ORDER BY id"
        ).fetchall()


def test_pages_need_a_session(client: TestClient) -> None:
    for path in PAGES:
        answer = client.get(path, follow_redirects=False)
        assert answer.status_code in (303, 307), path
        assert "/login" in answer.headers["location"], path


def test_pages_render_without_setup(client: TestClient) -> None:
    assert login(client).status_code == 303
    for path in PAGES:
        assert client.get(path).status_code == 200, path
    page = client.get("/automic/").text
    assert "nicht eingerichtet" in page
    assert "AWI öffnen" not in page
    assert "Die Freigabeliste ist leer" in client.get("/automic/start").text


def test_overview_shows_failures_hangs_and_the_awi_button(configured) -> None:
    client, settings = configured
    fill(settings)
    assert login(client).status_code == 303
    page = client.get("/automic/").text
    assert "JOBS.FEHLER" in page
    assert "JOBS.HAENGT" in page
    assert "fest" in page  # Grenze ohne Schätzung
    assert 'href="https://awi.example.test" target="_blank" rel="noopener noreferrer"' in page
    assert "REPORT.VERSTECKT" not in page


def test_runs_list_hides_reports_unless_asked(configured) -> None:
    client, settings = configured
    fill(settings)
    assert login(client).status_code == 303
    page = client.get("/automic/runs").text
    assert 'Läufe <span class="muted">(3)</span>' in page
    assert "REPORT.VERSTECKT" not in page
    assert "REPORT.VERSTECKT" in client.get("/automic/runs?type=alle").text
    assert "REPORT.VERSTECKT" in client.get("/automic/runs?type=REPORT").text
    failed = client.get("/automic/runs?state=failed").text
    assert "JOBS.FEHLER" in failed
    assert "JOBS.GUT" not in failed
    assert "JOBS.GUT" in client.get("/automic/runs?q=gut").text


def test_viewers_see_no_start_and_cannot_post(configured) -> None:
    client, settings = configured
    token = as_user(client, settings, "liest", ROLE_VIEWER)
    page = client.get("/automic/start").text
    assert "JOBS.BEISPIEL.TAEGLICH" in page
    assert "Starten …" not in page
    assert client.get("/automic/start?name=JOBS.BEISPIEL.TAEGLICH").status_code == 403
    fake = fake_of(client)
    for path in ("/automic/start", "/automic/fetches/start", "/automic/fetches/check"):
        data = {"csrf_token": token, "name": "JOBS.BEISPIEL.TAEGLICH", "confirm": "1"}
        assert client.post(path, data=data).status_code == 403, path
    assert fake.requests == []


def test_starting_needs_the_list_the_confirmation_and_is_logged(configured) -> None:
    client, settings = configured
    token = as_user(client, settings, "schreibt", ROLE_USER)
    fake = fake_of(client)
    confirm = client.get("/automic/start?name=jobs.beispiel.taeglich")
    assert confirm.status_code == 200
    assert "JOBS.BEISPIEL.TAEGLICH starten?" in confirm.text
    form = {"csrf_token": csrf_from(confirm.text), "name": "JOBS.BEISPIEL.TAEGLICH"}
    # Ohne Bestätigung, ohne Token, nicht in der Liste: nichts geht an Automic.
    unconfirmed = client.post("/automic/start", data=form, follow_redirects=False)
    assert unconfirmed.status_code == 303
    assert "msg=confirm" in unconfirmed.headers["location"]
    assert client.post("/automic/start", data={**form, "csrf_token": "x"}).status_code == 403
    other = {**form, "name": "JOBS.FREMD", "confirm": "1"}
    denied = client.post("/automic/start", data=other, follow_redirects=False)
    assert denied.headers["location"].endswith("msg=not_startable")
    assert client.get("/automic/start?name=JOBS.FREMD").status_code == 404
    assert fake.requests == []

    started = client.post("/automic/start", data={**form, "confirm": "1"})
    assert started.status_code == 200
    assert "JOBS.BEISPIEL.TAEGLICH gestartet, Lauf 9001" in started.text
    assert [(m, u.rsplit("/", 2)[-2:]) for m, u, _h, _b in fake.requests] == [
        ("POST", ["100", "executions"])
    ]
    assert audit(settings) == [
        ("Automic-Objekt starten", "JOBS.FREMD", "nicht freigegeben"),
        ("Automic-Objekt starten", "JOBS.BEISPIEL.TAEGLICH (Lauf 9001)", "gestartet"),
    ]
    assert token


def test_a_failed_start_is_reported_without_the_token(configured) -> None:
    client, settings = configured
    as_user(client, settings, "schreibt", ROLE_USER)
    fake = fake_of(client)
    fake.status = 403
    confirm = client.get("/automic/start?name=JOBS.BEISPIEL.TAEGLICH")
    data = {"csrf_token": csrf_from(confirm.text), "name": "JOBS.BEISPIEL.TAEGLICH", "confirm": "1"}
    answer = client.post("/automic/start", data=data)
    assert answer.status_code == 200
    assert "wurde nicht gestartet: Anmeldung abgelehnt (HTTP 403)" in answer.text
    assert TOKEN not in answer.text
    assert audit(settings)[-1][2] == "fehlgeschlagen"


def test_check_and_fetch_from_the_fetches_page(configured) -> None:
    client, settings = configured
    token = as_user(client, settings, "schreibt", ROLE_USER)
    fake = fake_of(client)
    recent = utc_now() - timedelta(hours=1)
    fake.runs = [row(1, activation=recent), row(2, activation=recent)]
    check = client.post("/automic/fetches/check", data={"csrf_token": token})
    assert check.status_code == 200
    assert "Verbindung in Ordnung: Automic meldet 2 Läufe im Mandanten." in check.text
    sync = client.app.state.automic.state.sync
    assert sync.run()[0]
    page = client.get("/automic/fetches").text
    assert "2 Läufe gelesen (erster Abruf)" in page
    assert "Gespeichert sind 2 Läufe" in page
    started = client.post(
        "/automic/fetches/start", data={"csrf_token": token}, follow_redirects=False
    )
    assert started.status_code == 303
    assert ("Verbindung zu Automic prüfen", "Automic", "ok") in audit(settings)


def test_fetch_without_setup_says_so(client: TestClient, settings) -> None:
    token = as_user(client, settings, "schreibt", ROLE_USER)
    answer = client.post(
        "/automic/fetches/start", data={"csrf_token": token}, follow_redirects=False
    )
    assert answer.headers["location"].endswith("msg=off")
    check = client.post("/automic/fetches/check", data={"csrf_token": token})
    assert "nicht vollständig eingetragen" in check.text


READ = {"Authorization": "Bearer " + "r" * 40}


def test_metrics_endpoint_delivers_automic_series(tmp_path: Path) -> None:
    settings = load_settings_api(env(tmp_path, API_READ_TOKEN="r" * 40))
    fill(settings)
    with make_client(settings) as client:
        text = client.get("/api/v1/monitoring/metrics", headers=READ).text
    assert "portal_automic_configured 1" in text
    assert 'portal_automic_run_failed{name="JOBS.FEHLER",run_id="1"' in text
    assert 'portal_automic_run_overdue_seconds{limit_seconds="14400",name="JOBS.HAENGT"' in text
    assert 'portal_automic_runs_last_day{state="failed",type="JOBS"} 1' in text
    assert "REPORT.VERSTECKT" not in text
    assert TOKEN not in text


def test_team_shown_only_with_rules(tmp_path: Path) -> None:
    """Seit 3.45.0: Sachgebiet nach Regel unter dem Objektnamen, sonst „Sachgebiet fehlt“."""
    settings = load_settings_api(env(tmp_path, AUTOMIC_TEAM_RULES="JOBS.FEHLER = Betrieb"))
    with make_client(settings) as client:
        fill(settings)
        assert login(client).status_code == 303
        page = client.get("/automic/runs").text
        assert '<div class="muted small">Betrieb</div>' in page
        assert "Sachgebiet fehlt" in page
        assert '<div class="muted small">Betrieb</div>' in client.get("/automic/").text
    plain = load_settings_api(env(tmp_path))
    with make_client(plain) as client:
        assert login(client).status_code == 303
        assert "Sachgebiet fehlt" not in client.get("/automic/runs").text
    with pytest.raises(ConfigError, match="AUTOMIC_TEAM_RULES: Zeile 1"):
        load_settings_api(env(tmp_path, AUTOMIC_TEAM_RULES="ohne Gleichheitszeichen"))


def test_a_run_shows_its_output_only_on_request(configured) -> None:
    """Seit 3.50.0: Seite eines Laufs; die Ausgabe holt erst der Klick aus Automic."""
    client, settings = configured
    fill(settings)
    fake = fake_of(client)
    fake.reports = {1: {"REP": ["Start\n<b>fett</b>\n", "Ende mit Fehler\n"], "LOG": None}}
    assert login(client).status_code == 303
    listed = client.get("/automic/runs").text
    assert '<a href="/automic/runs/1">JOBS.FEHLER</a>' in listed
    assert fake.requests == []
    page = client.get("/automic/runs/1").text
    assert "JOBS.FEHLER" in page
    assert 'href="/automic/runs/1?report=REP#output"' in page
    assert "Nicht in der Datenbank von Automic" in page
    assert "Einen Report wählen." in page
    assert "<pre" not in page
    assert [url.rsplit("/100", 1)[1] for _m, url, _h, _b in fake.requests] == [
        "/executions/1/reports"
    ]
    shown = client.get("/automic/runs/1", params={"report": "rep"}).text
    assert "Start\n&lt;b&gt;fett&lt;/b&gt;\nEnde mit Fehler\n</pre>" in shown
    assert "<b>fett</b>" not in shown
    # Ein Report, den Automic nicht nennt oder nicht in der Datenbank hält, wird nicht abgefragt.
    before = len(fake.requests)
    for kind in ("ACT", "LOG"):
        answer = client.get("/automic/runs/1", params={"report": kind})
        assert answer.status_code == 200
        assert f"Den Report {kind} gibt es für diesen Lauf nicht über die API." in answer.text
    assert all("/reports/" not in url for _m, url, _h, _b in fake.requests[before:])
    # Lauf ohne Report.
    assert "Automic nennt für diesen Lauf keinen Report." in client.get("/automic/runs/4").text


def test_a_run_page_needs_a_known_run_and_a_clean_address(configured) -> None:
    client, settings = configured
    fill(settings)
    fake = fake_of(client)
    assert client.get("/automic/runs/1", follow_redirects=False).status_code in (303, 307)
    assert login(client).status_code == 303
    for path in ("/automic/runs/999", "/automic/runs/abc", "/automic/runs/1" + "0" * 12):
        assert client.get(path).status_code == 404, path
    assert client.get("/automic/runs/1", params={"report": "../x"}).status_code == 404
    assert fake.requests == []
    # Ein Fehler von Automic steht auf der Seite, ohne Rohtext und ohne Token.
    fake.status = 403
    page = client.get("/automic/runs/1", params={"report": "REP"})
    assert page.status_code == 200
    assert "Die Ausgabe ließ sich nicht lesen: Anmeldung abgelehnt (HTTP 403)" in page.text
    assert TOKEN not in page.text


def test_read_only_users_may_read_the_output(configured) -> None:
    client, settings = configured
    fill(settings)
    fake_of(client).reports = {1: {"REP": ["nur lesen\n"]}}
    as_user(client, settings, "liest", ROLE_VIEWER)
    assert "nur lesen" in client.get("/automic/runs/1", params={"report": "REP"}).text


def test_without_setup_a_run_page_asks_nothing(tmp_path: Path) -> None:
    settings = load_settings_api(base_env(tmp_path))
    with make_client(settings) as client:
        fill(settings)
        assert login(client).status_code == 303
        page = client.get("/automic/runs/1")
        assert page.status_code == 200
        assert "Die Anbindung an Automic ist nicht eingerichtet." in page.text


# --- Beschreibung je startbarem Objekt (seit 3.58.0) --------------------------------------------


def test_admins_describe_startable_objects(configured) -> None:
    client, settings = configured
    assert login(client).status_code == 303
    page = client.get("/automic/start").text
    token = csrf_from(page)
    assert 'name="description"' in page
    form = {"csrf_token": token, "name": "jobs.beispiel.taeglich"}
    saved = client.post(
        "/automic/start/description",
        data={**form, "description": "  Tagesabschluss  Buchhaltung, Teil 1 "},
        follow_redirects=False,
    )
    assert saved.headers["location"].endswith("msg=description_saved")
    assert 'value="Tagesabschluss Buchhaltung, Teil 1"' in client.get("/automic/start").text
    confirm = client.get("/automic/start?name=JOBS.BEISPIEL.TAEGLICH").text
    assert "Tagesabschluss Buchhaltung, Teil 1 starten?" in confirm
    assert "JOBS.BEISPIEL.TAEGLICH" in confirm
    fake_of(client)
    started = client.post(
        "/automic/start", data={**form, "name": "JOBS.BEISPIEL.TAEGLICH", "confirm": "1"}
    )
    assert (
        "Tagesabschluss Buchhaltung, Teil 1 (JOBS.BEISPIEL.TAEGLICH) gestartet, Lauf 9001"
        in started.text
    )
    too_long = client.post("/automic/start/description", data={**form, "description": "x" * 301})
    assert too_long.status_code == 400
    assert "höchstens 300 Zeichen" in too_long.text
    stranger = {**form, "name": "JOBS.FREMD", "description": "geht nicht"}
    assert client.post("/automic/start/description", data=stranger).status_code == 404
    assert (
        client.post(
            "/automic/start/description", data={**form, "csrf_token": "x", "description": "a"}
        ).status_code
        == 403
    )
    client.post("/automic/start/description", data={**form, "description": " "})
    assert AutomicRepository(Database(settings.database_path)).start_descriptions() == {}
    assert (
        "Beschreibung eines Automic-Objekts setzen",
        "JOBS.BEISPIEL.TAEGLICH",
        "gespeichert",
    ) in audit(settings)


def test_users_see_descriptions_but_cannot_change_them(configured) -> None:
    client, settings = configured
    AutomicRepository(Database(settings.database_path)).set_start_description(
        "JOBP.BEISPIEL.MONAT", "Monatsabschluss", "admin"
    )
    token = as_user(client, settings, "schreibt", ROLE_USER)
    page = client.get("/automic/start").text
    assert "Monatsabschluss" in page
    assert 'name="description"' not in page
    denied = client.post(
        "/automic/start/description",
        data={"csrf_token": token, "name": "JOBP.BEISPIEL.MONAT", "description": "anders"},
    )
    assert denied.status_code == 403
    assert "Monatsabschluss starten?" in client.get("/automic/start?name=JOBP.BEISPIEL.MONAT").text


def test_overview_lists_are_tabs_with_counters(configured) -> None:
    """Die Kennzahlen bleiben oben, die vier Listen sind
    Reiter; die Kennungen sind die bisherigen Sprungmarken."""
    client, settings = configured
    assert login(client).status_code == 303
    keys = ["fehlgeschlagen", "zu-lange", "ungewoehnlich", "bleibt-aus"]
    empty = client.get("/automic/").text
    assert re.findall(r'<a id="tab-([a-z-]+)"', empty) == keys
    # Ohne Einträge steht der erste Reiter vorn.
    assert 'href="#fehlgeschlagen" data-tab-selected' in empty
    fill(settings)
    page = client.get("/automic/").text
    for key in keys:
        assert f'id="{key}" data-tab-panel' in page
        assert page.count(f'id="{key}"') == 1
    assert page.count("data-tab-selected") == 1
    assert 'data-tab-selected>Fehlgeschlagen <span class="tab-count">1</span></a>' in page
    assert '>Läuft zu lange <span class="tab-count">1</span></a>' in page
    assert '>Bleibt aus <span class="tab-count">0</span></a>' in page
    assert page.index("<h2>Letzte 24 Stunden</h2>") < page.index('class="page-tabs"')
    assert 'href="#zu-lange"' in page
    assert "/-/static/tabs.js" in page
    # Ist der Fehler geklärt, steht der nächste Reiter mit Einträgen vorn.
    cleared = client.post(
        "/automic/geklaert",
        data={"csrf_token": csrf_from(page), "name": "JOBS.FEHLER"},
        follow_redirects=False,
    )
    assert cleared.headers["location"].endswith("#fehlgeschlagen")
    assert 'href="#zu-lange" data-tab-selected' in client.get("/automic/").text
